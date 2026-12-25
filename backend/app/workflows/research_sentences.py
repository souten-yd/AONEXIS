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
from urllib.parse import urlsplit

from app.workflows.claim_check import _terms

MIN_CHARS, MAX_CHARS = 30, 240      # これより短い行（表の升・見出し）は次とつなぎ、長い文は読点か空白で切る
PLACE_CHARS = 40                    # 見出し 1 つを見せる字数
LEAD_CHARS, LEAD_REACH = 120, 8     # 前置きの文（「東京都墨田区では、以下の改正を…」）を見せる字数と、いくつ下の文までに付けるか
COLUMN_CHARS = 16                   # 表の列の名前を見せる字数
CELLS_CHARS = 140                   # 短い行が続く所（表）を 1 つにまとめる長さ
Point = tuple[int, int]             # (資料の番号, 文の番号)。どちらも 1 始まり。文の 0 は「資料だけ」
_END = re.compile(r"[。．！？!?]+[」』）)\]*]*|\.(?=\s+[A-Z0-9“\"(\[])")
_HEADING = re.compile(r"^(#{1,6})[ \t]+(\S[^\n]{0,300})$", re.M)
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
_PRICE = re.compile(r"費用|価格|料金|値段|相場|コスト|cost|price", re.I)
_MONEY = re.compile(r"\d\s*(?:円|万円|億円|ドル|ユーロ)|[¥￥$€£]\s*\d")
_CLOSED = re.compile(r"[。．.!！」）)]$")
_FINISHED = re.compile(r"[。．.!！?？」）):：]\s*$")
_ASK = re.compile(r"[？?]\s*$")
_LINKS = re.compile(r"https?://|(?:[\w.-]+/){3,}|©|Cookie|cookie|ログイン|関連記事|お問い合わせ|Sign in")

# すぐ前の文の値や言い切りに、条件・比べた相手・断りを付ける文。前の文を渡すなら一緒に渡す（離すと「最大」「1 社の 22 件」「全国平均としては扱えない」が落ちる）
_HEDGE = re.compile(r"^\W{0,3}(?:ただし|しかし|もっとも|なお|一方|※|However|But\b|Note)|扱えな|扱えませ|とは限|に限[りるっ]|以外|を除|同等|比べ|比較し|例であり|参考値"
                    r"|\b(?:compared (?:to|with)|relative to|baseline|on average|averages?|only (?:for|when|in|on)|challenge|in contrast|limited to)\b", re.I)
# 中身でなく、ページそのものの日付や連絡先を言う短い文（「最終更新日：2026年1月29日」を、事業の出来事として書いたことがある）
_ABOUT_PAGE = re.compile(r"^\W*(?:最終更新|更新日|公開日|掲載日|投稿日|last (?:updated|modified)|(?:updated|published|posted) on)[^。]{0,40}。?$", re.I)


# 下に並ぶ物が何の話か（どこの・いつの・何人の）を言う前置き。離れた下の行だけを渡すと、墨田区の条例を全国の決まりとして、2019 年の調査を今の話として書いた（2026-12-26 の伏せた採点）
_LEADS = re.compile(r"以下(?:の|に|は|が)|下記|下の(?:表|図|一覧)|次の(?:とおり|通り|よう|表|一覧|[0-9０-９一二三四五六七八九]+\s?(?:つ|点|種類))|次に(?:示|挙)|表の(?:とおり|通り)|\bas follows\b|\bthe following\b|[:：]\s*$", re.I)


def hedged(text: str) -> bool:
    """前の文の値や言い切りに、条件や断りを付ける文か。"""
    return bool(_HEDGE.search(text))


def _worth(sentences: list[Sentence], focus: str, places: list[str] | None = None) -> list[float]:
    """文ごとの、渡す値打ち。focus の語（どの文にもある語は軽く数える）と、言い切った文・単位つきの数値を高く、目次・問いかけ・リンクの並びを低く。
    places（見出しと列の名前）の語も、文の語に数える: 料金表の行「| A | 5,500円 | 165,000円 |」には「費用」の語が無い。費用を探しているときは、金額のある文を先にする。"""
    own, money = _terms(focus), bool(_PRICE.search(focus))
    has = [own & _terms(f"{place} {s.text}") for s, place in zip(sentences, places or [""] * len(sentences))]
    count = Counter(t for terms in has for t in terms)
    weight = {t: math.log(1 + len(sentences) / n) for t, n in count.items()}
    hits = [sum(weight[t] for t in terms) for terms in has]
    top = max(hits, default=0) or 1.0
    base = [hit / top + 0.35 * bool(_CLOSED.search(s.text) or "|" in s.text and len(_FIGURE.findall(s.text)) > 1) + 0.15 * min(2, len(_FIGURE.findall(s.text))) - 0.5 * bool(_ASK.search(s.text))
            - 0.5 * bool(_LINKS.search(s.text)) - 0.4 * (len(s.text) < 25) - 0.3 * (s.text.startswith("#") and not _CLOSED.search(s.text)) + 0.4 * (money and bool(_MONEY.search(s.text))) for hit, s in zip(hits, sentences)]
    out = [b + 0.25 * max(base[i - 1] if i else 0, base[i + 1] if i + 1 < len(base) else 0) for i, b in enumerate(base)]
    return [max(w, 0.95 * out[i - 1]) if i and hedged(s.text) and _FIGURE.search(sentences[i - 1].text) else w for i, (w, s) in enumerate(zip(out, sentences))]


def _opened(sentences: list[Sentence], i: int) -> list[int]:
    """i 番目（0 始まり）の文が、句点の無い短い行の並び（方法・効果・費用を縦に並べた札）の途中なら、その前の文。2 つまで。
    札の頭にある物の名前を渡さないと、上に見える別の物の値になる（MiSight の「3 年で約 59%」が、オルソケラトロジーの値になった。2026-12-25）。"""
    out: list[int] = []
    while len(out) < 2 and i > 0 and not re.match(r"[#|]", sentences[i].text) and "|" not in sentences[i - 1].text and not _FINISHED.search(sentences[i - 1].text):
        i -= 1
        out.append(i)
    return out


def _beside(sentences: list[Sentence], i: int) -> list[int]:
    """i 番目（0 始まり）の文のすぐ後と、すぐ前の文。同じ見出しの下の、普通の文だけ。
    点の高い文だけを飛び飛びに渡すと、隣の文に書いてある断り（計算例・比べられない・設定の消し忘れが原因・対象は子ども）が書き手に見えず、
    伏せた採点の 4 回目で、間違いの多くがこれだった（2026-12-25。docs/design-research-renewal.md §10）。"""
    def plain(j: int) -> bool:
        return 0 <= j < len(sentences) and "|" not in sentences[j].text and not _LINKS.search(sentences[j].text)
    if "|" in sentences[i].text:      # 表の行には、表の始めの 2 つ（列の名前と、試算の前提になる行）
        top = i
        while top and "|" in sentences[top - 1].text and not sentences[top].text.startswith("#"):
            top -= 1
        return [j for j in (top, top + 1) if j < i]
    return [j for j, new in ((i + 1, i + 1), (i - 1, i)) if plain(j) and not sentences[new].text.startswith("#")]


def pick(sentences: list[Sentence], focus: str, room: int, places: list[str] | None = None) -> list[int]:
    """focus に答える文の番号（1 始まり・文書の順）を、すぐ前後の文ごと、字数の枠に収まるだけ。同じ文の繰り返しは 1 つだけ。"""
    kept = [i for i, s in enumerate(sentences, 1) if not _ABOUT_PAGE.search(s.text)]
    if sum(len(sentences[i - 1].text) for i in kept) <= room:
        return kept
    worth = _worth(sentences, focus, places)
    chosen, seen = set(), set()
    for i in sorted(range(len(sentences)), key=lambda i: (-worth[i], i)):
        if sentences[i].text in seen or i + 1 not in kept or i + 1 in chosen:
            continue
        whole = [i, *(j for j in _opened(sentences, i) if j + 1 not in chosen)]
        if sum(len(sentences[j].text) for j in whole) <= room:
            chosen |= {j + 1 for j in whole}
            seen |= {sentences[j].text for j in whole}
            room -= sum(len(sentences[j].text) for j in whole)
            for j in _beside(sentences, i):
                if j + 1 in kept and j + 1 not in chosen and sentences[j].text not in seen and len(sentences[j].text) <= room:
                    chosen.add(j + 1)
                    seen.add(sentences[j].text)
                    room -= len(sentences[j].text)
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


_RULED = re.compile(r"^\s*\|?(?:\s*:?-{2,}:?\s*\|)+(?:\s*:?-{2,}:?)?\s*$")


def _cells(line: str) -> list[str]:
    return [" ".join(c.split()) for c in line.strip().strip("|").split("|")] if "|" in line else []


def _columns(body: str, at: int) -> list[str]:
    """at より上の、続いている表の列の名前（区切り線のすぐ上の行）。"""
    above = body[:at].split("\n")[:-1]
    for i in range(len(above) - 1, 0, -1):
        if "|" not in above[i]:
            return []
        if _RULED.match(above[i]):
            return _cells(above[i - 1])
    return []


def publisher(source: dict) -> str:
    """書き手に見せる、資料の出どころ。検索エンジンの名前を見せると、「DuckDuckGoの研究では」と、調べた人の名前として書いた（2026-12-25 の伏せた採点）。"""
    url = str(source.get("url") or "")
    return (urlsplit(url).hostname or "").removeprefix("www.") if url.startswith(("http://", "https://")) else str(source.get("source") or "")


class Shelf:
    """1 本の調査の資料と、その文。番号は 1 始まり。"""

    def __init__(self, sources: list[dict]) -> None:
        self.sources = sources
        self._split: dict[int, list[Sentence]] = {}
        self._titles: dict[int, list[tuple[int, int, str]]] = {}

    def sentences(self, n: int) -> list[Sentence]:
        if n not in self._split:
            self._split[n] = split(str(self.sources[n - 1].get("snippet") or "")) if 1 <= n <= len(self.sources) else []
        return self._split[n]

    def text(self, n: int, s: int) -> str:
        own = self.sentences(n)
        return own[s - 1].text if 1 <= s <= len(own) else ""

    def title(self, n: int) -> str:
        return " ".join(str(self.sources[n - 1].get("title") or "").split())

    def place(self, n: int, s: int) -> str:
        """文のある所の見出し（2 段まで）。文だけを渡すと、だれの・何の値かが分からない
        （料金のページで、レッドライト治療の 2 年目の費用を、隣の治療の費用として書いた。2026-12-25）。"""
        own, body = self.sentences(n), str(self.sources[n - 1].get("snippet") or "")
        if not 1 <= s <= len(own):
            return ""
        if n not in self._titles:
            title = "".join(self.title(n).split())
            found = [(m.start(), len(m[1]), name[:PLACE_CHARS]) for m in _HEADING.finditer(body) if (name := " ".join(m[2].split()).strip("# ")) and "".join(name.split()) not in title]
            whole = min((level for _, level, _ in found), default=0)      # いちばん上の段が 1 つだけなら、ページの題名
            self._titles[n] = [x for x in found if x[1] > whole] if sum(level == whole for _, level, _ in found) == 1 and len(found) > 1 else found
        path: list[tuple[int, str]] = []
        for at, level, name in self._titles[n]:
            if at >= own[s - 1].at:      # 自分の頭の見出しは、文に書いてある
                break
            path = [*(p for p in path if p[0] < level), (level, name)]
        if own[s - 1].text.startswith("#"):      # 文の頭の見出しより上の段だけ
            path = [p for p in path if p[0] < len(own[s - 1].text) - len(own[s - 1].text.lstrip("#"))]
        return " ＞ ".join(name for _, name in path[-2:])

    def lead(self, n: int, s: int) -> int:
        """文の上にある、前置きの文の番号（同じ見出しの下の、いちばん近い物。無ければ 0）。"""
        own = self.sentences(n)
        for k in range(s, max(1, s - LEAD_REACH), -1):
            if own[k - 1].text.startswith("#"):
                return 0
            if _LEADS.search(own[k - 2].text) and "|" not in own[k - 2].text and not _LINKS.search(own[k - 2].text):
                return k - 1
        return 0

    def around(self, n: int, s: int) -> str:
        """文を選ぶときに、文の語に数える言葉（見出しと列の名前）。"""
        one = self.sentences(n)[s - 1]
        return f"{self.place(n, s)} {' '.join(_columns(str(self.sources[n - 1].get('snippet') or ''), one.at)) if '|' in one.text else ''}"

    def told(self, n: int, s: int) -> str:
        """モデルに見せる文。表の行には、値 1 つずつに列の名前を付ける（「| 目薬 | 検査: 5,500円 | 初年度: 約 30,000円 |」）。
        列の名前を 1 度だけ見せると、数え間違えて、検査代を初年度の費用として書いた（2026-12-25）。"""
        own, body = self.sentences(n), str(self.sources[n - 1].get("snippet") or "")
        if not 1 <= s <= len(own) or own[s - 1].text.count("|") < 2:
            return self.text(n, s)
        at, end = own[s - 1].at, own[s - 1].end
        head = _columns(body, at)
        if at and body[at - 1] != "\n":      # 長い行の途中で切れた文は、どの列からかが分からない
            return self.text(n, s)
        out, lines = [], body[at:end].split("\n")
        for i, line in enumerate(lines):
            cells = _cells(line)
            if i + 1 < len(lines) and len(cells) > 1 and _RULED.match(lines[i + 1]):
                head = cells
            elif _RULED.match(line):
                continue
            elif len(cells) > 1 and len(cells) == len(head):
                out.append("| " + " | ".join(f"{h[:COLUMN_CHARS]}: {c}" if i and h and h != c else c for i, (h, c) in enumerate(zip(head, cells)) if c) + " |")
            elif line.strip():
                out.append(" ".join(line.split()))
        return " ".join(out) or self.text(n, s)

    def lines(self, points: Iterable[Point], mark: Iterable[Point] = ()) -> list[str]:
        """文を番号つきで並べる。見出しの所が変わるたびに〔見出し〕の行を、間の文を飛ばした所に「…」を挟む。mark の文には「→」を付ける。
        並べない文が前置き（「2019 年の調査では次のとおり」）なら、それも〔 〕に入れる。"""
        points = list(points)
        out, last, before, mark = [], ("", 0), (0, 0), set(mark)
        for n, s in points:
            lead = self.lead(n, s)
            told = self.text(n, lead)[-LEAD_CHARS:] if lead and (n, lead) not in points else ""
            if (here := " ＞ ".join(filter(None, (self.place(n, s), told)))) and (here, n) != last:
                out.append(f"〔{here}〕")
            elif before[0] == n and s > before[1] + 1:
                out.append("…")
            last, before = (here, n), (n, s)
            out.append(f"[{n}.{s}] {'→ ' if (n, s) in mark else ''}{self.told(n, s)}")
        return out

    def across(self, numbers: Iterable[int], focus: str, room: int, per: int = 2, *, valued: bool = True) -> list[Point]:
        """numbers の資料の全部から、focus に答えていそうな、値のある文（valued=False なら値の無い文も）。1 件の資料から per 個まで。
        資料は 1 つの観点にしか渡さないので、別の観点で集めた資料に載っている値段や年齢が、抜けていた。"""
        pool = [(n, s, x) for n in numbers for s, x in enumerate(self.sentences(n), 1) if (not valued or _FIGURE.search(x.text)) and len(x.text) >= 12 and not _ASK.search(x.text) and not _LINKS.search(x.text)]
        own, money = _terms(focus), bool(_PRICE.search(focus))
        has = [own & _terms(f"{self.around(n, s)} {x.text}") for n, s, x in pool]
        count = Counter(t for terms in has for t in terms)
        hits = [sum(math.log(1 + len(pool) / count[t]) for t in terms) for terms in has]
        top = max(hits, default=0.0)
        scored = [(hit / top + 0.5 * (money and bool(_MONEY.search(x.text))) + 0.1 * min(2, len(_FIGURE.findall(x.text))), n, s) for hit, (n, s, x) in zip(hits, pool) if top and hit >= 0.5 * top]
        out: list[Point] = []
        for _, n, s in sorted(scored, key=lambda x: (-x[0], x[1], x[2])):
            if sum(m == n for m, _ in out) < per and len(self.text(n, s)) <= room:
                out.append((n, s))
                room -= len(self.text(n, s))
        return sorted(out)

    def beside(self, points: Iterable[Point], room: int) -> list[Point]:
        """points と、それぞれのすぐ前後の文（足す分は room 字まで）。"""
        out = set(points)
        for n, s in sorted(out):
            for j in _beside(self.sentences(n), s - 1):
                if (n, j + 1) not in out and len(self.text(n, j + 1)) <= room:
                    out.add((n, j + 1))
                    room -= len(self.text(n, j + 1))
        return sorted(out)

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
        own = self.sentences(n)
        picked = pick(own, f"{source.get('query', '')} {focus}", room, [self.around(n, s) for s in range(1, len(own) + 1)] if sum(len(x.text) for x in own) > room else None)
        return f"[{n}] ({publisher(source)}{note}) {self.title(n)}\n" + "\n".join(self.lines((n, s) for s in picked))
