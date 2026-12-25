"""書き手の返事を、一覧の行（文と、指された文の番号）に読む。多すぎる行は選んで減らす（設計: docs/design-research-renewal.md §2.2 の 5）。

書き手には「12.3 内容」の形を頼むが、返事の書き方はそろわない（「[12] 12.3 内容」「12 12.3 内容」「12.12.3. 内容」「12.3.12 内容」「12.3.12.8 内容」「12 内容」「[12]」だけの見出し行の後に内容、など。
2026-12-25 の実測: 手元のコードの調査で 51 行に文の番号が本文として残り、製品の比較では 1 行も読めずに章が丸ごと落ちた）。どの形も、行の頭の [12.3] にそろえてから読む。
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable

from app.workflows import research_match as rm
from app.workflows.claim_check import _terms
from app.workflows.research_sentences import Point, points_of, tidy, unmarked

MOST = 12            # 1 つの観点の行の数の上限
PER_SOURCE = 3       # 1 つの観点に、1 件の資料から載せる行の数の上限
SERIES, SERIES_MOST = 3, 6      # 同じ形の行がこれだけ並んだら 1 行にまとめる・まとめた 1 行に並べる数
BACKERS = 6          # 同じ文を書いた資料を、ここまで 1 行に集める（1 回の照合に渡す根拠の文を増やしすぎない）
NEARLY = 0.75        # 結論の語のこれだけが一覧の 1 行にあれば、その行を写した物とみなす
SAME = 0.6           # 同じ文を指す 2 つの行が、語のこれだけを共にすれば、同じ行とみなす

_MARK = r"\[\d+(?:\.\d+)?\]"      # tidy() を通した印: [12]・[12.3]
_NUMBER = r"\d{1,3}[.．]\d{1,3}"
# 「2.4 倍に」のような、数字で始まる本文。後に漢字が続けば別の語（「日本の」「台湾の」「人工知能は」）
_UNIT = r"(?:[%％万億兆]|[倍円年月日度台件人回秒分社割点個本枚](?![一-鿿])|時間(?![一-鿿])|ポイント|パーセント|インチ|(?:[kMGT]?(?:Wh?|B|Hz|A|Ah|V)|m[AVWs]|[kmcnµ]?[mg]|[Kx])(?![A-Za-z]))"
# 文の番号の前に、資料の番号だけを重ねて書くことがある: 「[12] 12.3」「12 12.3」「12. 12.3」「12.12.3」
_TWICE = r"(?:[\[［【]\s*(?P<box>\d{1,3})\s*[\]］】]\s*|(?P<bare>\d{1,3})(?:[.．:：、)）]\s*|\s+)(?=(?P=bare)[.．]\d))?"
_MORE = r"(?:[.．]\d{1,3}(?![.．]?\d))?"      # 文の番号の後に付く、意味の無い 3 つ目の数（「8.81.1 計画の前に」。観点の全部の行に付くことがある）
_AHEAD = re.compile(rf"^(\s*(?:[-*・•]\s*)?){_TWICE}(?P<numbers>(?P<first>\d{{1,3}})[.．]\d{{1,3}}(?:[.．](?P=first)[.．]\d{{1,3}}|{_MORE}[.．]?[\s,，、・]+{_NUMBER})*){_MORE}[\s:：、.．)）|]+(?![\s:：、.．)）|]|{_UNIT})(?P<body>.*)$")
_CHAIN = re.compile(r"^(\s*(?:[-*・•]\s*)?)(\d{1,3})((?:[.．]\d{1,3}){3,8})(?=[\s:：、])")      # 「17.55.80.85 」は、資料 17 の 55・80・85 番目の文
_TAIL = re.compile(r"((?:\s*[\[［【][\d.．,，、\s]+[\]］】])*)\s*[。.]?\s*$")      # 行の終わりの印
_INNER = re.compile(r"\[(\d[\d.,，、\s]*)\]")
_LEAD = re.compile(rf"\s*(?:{_MARK}\s*)+[^\s\[\]{{}}\",:]")      # 行頭の [1] の後に文が続く行（JSON の切れ端ではない）
_LED = re.compile(r"\s*(?:[-*・•]\s*)?\[(\d+)\.\d+\]")            # 行の頭の、文を指す印
_ONLY = re.compile(rf"\s*(?:[-*・•]\s*)?(?:{_MARK}\s*)+[。.]?\s*")        # 番号だけの行
_BULLET = re.compile(r"^\s*(?:[-*・•]\s*)?(?:\d+[.)．](?!\d)\s*)?")


_BARE = re.compile(rf"^\s*(?:[-*・•]\s*)?(\d{{1,3}})(?:[.．:：、)）](?!\d)\s*|\s+)(?!\d{{0,3}}[.．]\d|なし|{_UNIT})(\S.{{5,}})$")      # 「45 内容」


_THREE = re.compile(r"(\s*(?:[-*・•]\s*)?)(\d{1,3})[.．]\s?(\d{1,3})(?=[.．]\d{1,3}[\s:：、.．])")      # 「1.17.17 内容」


def _unlisted(lines: list[str], allowed: set[int]) -> list[str]:
    """依頼の例の「1.」まで写し、全部の行の頭に同じ数を重ねた返事（「1.4.13 …」「1.17.17 …」）から、その数を外す。
    外さないと全部が資料 1 の文と読まれ、照合で 1 行も残らない（2026-12-25、いちばん大事な章が空になった）。後ろに付く意味の無い数（「8.81.1」）とは、
    頭の数だけが同じで、2 つ目が渡した資料の番号としてばらけていることで見分ける。"""
    found = [m for line in lines if (m := _THREE.match(line))]
    second = {int(m[3]) for m in found}
    if len(found) < 3 or len({m[2] for m in found}) > 1 or len(second) < 3 or not second <= allowed:
        return lines
    return [m[1] + line[m.start(3):] if (m := _THREE.match(line)) else line for line in lines]


def _bare(lines: list[str], allowed: set[int]) -> list[str]:
    """文の番号を書かず、資料の番号だけを頭に置いた行（「1 2026年10月から…」）を [1] の行にする。1・2・3 と並ぶだけの箇条書きの番号とは、
    同じ返事に「12.3 内容」か「12 なし」の行があること、または番号が 1 からの通しでないことで見分ける。"""
    found = {i: m for i, line in enumerate(lines) if (m := _BARE.match(line)) and int(m[1]) in allowed and not re.search(r"[\]］】]\s*[。.]?\s*$", line)}
    styled = any(_LED.match(_headed(line)) or re.match(r"\s*[-*・•]?\s*\d{1,3}[.．:：]?\s*なし", line) for line in lines)
    if not styled and [int(m[1]) for m in found.values()] == list(range(1, len(found) + 1)):
        return lines
    return [f"[{found[i][1]}] {found[i][2]}" if i in found else line for i, line in enumerate(lines)]


_LISTED = re.compile(rf"^(\s*(?:[-*・•]\s*)?)\d{{1,3}}[.．)）]\s+(?=\d{{1,3}}[.．]\d{{1,3}}\s+(?!{_UNIT}))")      # 「17. 43.99 内容」。別の資料の文を使ったとき、始めの資料の番号が残る（売上の章が丸ごと「書けなかった」になった。2026-12-25）


def _headed(line: str) -> str:
    """行の頭の「12.3 」「[12] 12.3. 」「12.3.12 」を [12.3] にする。本文の数字（「2.4 倍に増えた」）と、終わりに別の資料の印がある行はそのまま。"""
    line = _LISTED.sub(r"\1", line)
    line = _CHAIN.sub(lambda m: m[1] + ", ".join(f"{m[2]}.{s}" for s in dict.fromkeys(re.findall(r"\d+", m[3])) if s != m[2]), line)
    m = _AHEAD.match(line)
    if not m:
        return line
    source, body = m["box"] or m["bare"], m["body"]
    numbers = re.sub(rf"(?<=\d)[.．](?={m['first']}[.．]\d)", ", ", m["numbers"])      # 「15.9.15.24」は 15.9 と 15.24
    numbers = re.sub(rf"({_NUMBER})(?:[.．]\d{{1,3}})?[.．]?(?!\d)", r"\1", numbers)      # 「1.9.15 1.16」は 1.9 と 1.16、「4.15. 4.15」は 4.15
    sources = {n.split(".")[0] for n in re.split(r"[\s,，、・]+", numbers.replace("．", "."))}
    end = {str(n) for n, _ in points_of(tidy(_TAIL.search(body).group(1)))}
    if (source and source not in sources) or (end and not source and not end & sources):
        return line
    return f"{m[1]}[{numbers}] {body}"


def _plain(line: str) -> str:
    """文の番号を頭に置いた行の、途中の [1, 2] は本文（コードの一覧など）。引用の印と読み違えないよう、丸括弧にする。"""
    if not (m := _LED.match(line)):
        return line
    tail = _TAIL.search(line).start(1)
    return line[:m.end()] + _INNER.sub(r"(\1)", line[m.end():tail]) + line[tail:] if tail > m.end() else line


def marks(text: str) -> str:
    """出典の番号の書き方をそろえる（research_sentences.tidy）。番号を文の前に置いた行は、一覧の項目にする。
    番号だけの行は、すぐ上の文へつなぐ。ただし、下の行がその資料の文の番号で始まるときと、上の行が自分の番号を持つときは、資料の見出しなので捨てる。"""
    read = [tidy(_plain(_headed(line))) for line in text.splitlines()]
    lines: list[str] = []
    for i, line in enumerate(read):
        above = next((k for k in range(len(lines) - 1, -1, -1) if lines[k].strip()), None)
        if _ONLY.fullmatch(line):
            points = points_of(line)
            below = _LED.match(next((x for x in read[i + 1:] if x.strip()), ""))
            if not any(s for _, s in points) and (below and int(below.group(1)) in {n for n, _ in points} or above is not None and _LED.match(lines[above])):
                continue
            if above is not None and not re.search(r"[\[{,:\"]\s*$|^\s*#", lines[above]):
                lines[above] = lines[above].rstrip() + "".join(re.findall(_MARK, line))
                continue
        lines.append(f"- {line.strip()}" if _LEAD.match(line) else line)
    return "\n".join(lines)


def cited(text: str) -> bool:
    """出典の番号の付いた文が 1 つでもあるか（JSON の切れ端の中の [1] は数えない）。"""
    return any(re.search(_MARK, line) and not re.match(r"\s*[\[{}\]\"]", line) for line in text.splitlines())


# 何を調べたかだけを言い、結果を言わない行（「18 の試験で、2 つの療法の効果が検討された。」）
# 「〜と評価されている」「〜を始めることを検討している」は、中身のある行なので残す
_NO_RESULT = re.compile(r"(?:効果|影響|関連|関係|違い|有効性|安全性|有用性|役割|コスト|費用|価格|料金|性能|速度|精度|[人件名例])(?:が|は|も|を|について|に関して)、?(?:検討|比較|評価|検証|調査|分析|解析)(?:が行われ|を行っ|が実施され|され|し)(?:た|ている|ています)[。.]?$"
                        r"|を対象(?:と|に)し(?:た|ている)[^、。]{0,30}(?:試験|研究|調査|解析)(?:である|です)?[。.]?$|(?:試験|研究|調査|レビュー|解析)は[^。]{0,120}を対象としている[。.]?$"
                        r"|を[^、。]{0,30}、?[^、。]{0,20}(?:メタ解析|メタ分析|システマティックレビュー|系統的レビュー)(?:し|を行っ)(?:た|ている)[。.]?$|(?:評価|検討|検証|調査|比較|分析|解明|確認)(?:すること)?を目的と(?:し|する)(?:た|ている|ものである)?[。.]?$")
# 「本記事では、タイプ別の料金を比較して解説していく。」は、その記事が何を書くかを言うだけで、分かったことではない
_ABOUT_PAGE = re.compile(r"^(?:本|この|当)(?:記事|ページ|サイト|コラム|資料|ガイド)(?:では|は).{0,120}(?<!と)(?:解説|紹介|説明|比較|まとめ)[^、。]{0,12}[。.]?$")
_MIXED = re.compile(r"[가-힣][ぁ-んァ-ヶ]|[ぁ-んァ-ヶ][가-힣]")      # 「従来の리튬イオン電池」。日本語の文に、別の文字が混じって壊れた行
_BLANK = re.compile(r"\s*[（(](?:(?:特に)?(?:なし|無し|不明|記載なし)|[（(\[]\d{1,3}\.\d{1,3}[\])）]|)[)）](?=[。.]?$)")      # だれの値かを書くよう頼むと、分からないときに「（なし）」と付ける。文の番号を「（[6.21]）」と括弧に入れることもある
_NOT_WRITTEN = re.compile(r"(?:記載|記述|言及)(?:は|が|の|も)?(?:なし|無し|ない|無い|見当たらない|ありません)[。.]?$")      # 「効果の数値の記載なし。」は、資料への感想で、分かったことではない
_ABOUT_COUNT = re.compile(r"20\d\d\s?年|\d+\s?(?:選|つ|種類|社|製品|点|項目)")      # 前置きにも出る数（「2026年最新」「おすすめ10選」）
_TABLE = re.compile(r"^\s*\|| \| [^|]*[^|\s] \| [^|]*[^|\s] \| |\d \| \d[^|]* \| \d")
_NOTHING = re.compile(r"\W{0,6}(?:(?:資料\s{0,2})?\[?\d{1,3}(?:\.\d{1,3}){0,2}\]?[\s.:：、]{0,4})?(?:該当)?\s?(?:なし|無し)[。.]?")
_HANDED = re.compile(r"\s*[（(]\s*\d{1,3}\.\d{1,3}(?:\s*[,，、・]\s*\d{1,3}\.\d{1,3})+\s*[)）]")      # 本文に残った文の番号の並び「（45.17, 17.17）」


def _unnumbered(body: str, points: list[Point]) -> str:
    """文の番号が本文に混じった所（「5.8, 5.30 5.8は…」「（45.17, 17.17）」）から、その番号を消す。自分の出典と同じ綴りで、行の頭にあるか、すぐ「は」が続く物だけ（「5.8 倍」は値）。"""
    body = _HANDED.sub("", body)
    own = "|".join(rf"{n}\.{s}" for n, s in points if s)
    if own:
        body = re.sub(rf"(?<![\d.])(?:{own})は、?", "", body)
        body = re.sub(rf"^(?:(?:{own})(?![\d.])[\s,，、・]*)+(?![\s,，、・]|{_UNIT})", "", body)
    return body.strip()


def _tabular(body: str) -> bool:
    """表の 1 行をそのまま写した物か。読んでも何の値か分からない。式の a || b・|r| と、型の str | None は別。"""
    return bool(_TABLE.search(body)) or body.replace("||", "").count("|") >= 2 and not re.search(r"[はがをにで]", body)


def items(text: str, allowed: set[int]) -> list[tuple[str, list[Point]]]:
    """一覧の項目を (文, 指された文の番号) で。見出し・JSON の切れ端・出力の上限で途切れた最後の項目と、出典の無い項目を除く。
    渡していない資料の番号（根拠を見ずに付けたもの）は、出典と数えない。"""
    lines = [line for line in marks("\n".join(_bare(_unlisted(text.splitlines(), allowed), allowed))).splitlines() if line.strip() and not line.lstrip().startswith("#")]
    if len(lines) > 1 and not re.search(r"[。．.!?！？)）\]]\s*$", lines[-1]):
        lines.pop()
    out: dict[str, list[Point]] = {}
    for line in lines:
        points = [p for p in points_of(line) if p[0] in allowed]
        exact = {n for n, s in points if s}
        body = _BLANK.sub("", _unnumbered(_BULLET.sub("", unmarked(line)), points))
        if points and cited(line) and len(body) >= 6 and not _tabular(body) and not _NOT_WRITTEN.search(body) and not _MIXED.search(body) and not (_ABOUT_PAGE.search(body) and not re.search(r"\d", _ABOUT_COUNT.sub("", body))):
            own = out.setdefault(body, [])      # 同じ文は 1 行だけ。別の資料から同じ文を書いたなら、出典を足す（支えるかは照合が資料ごとに見る）
            own += [p for p in points if (p[1] or p[0] not in exact) and p not in own and len(own) < BACKERS]
    return list(out.items())


def nothing(text: str) -> bool:
    """「この資料には答えが無い」だけの返事か（断り・崩れた返事とは違い、もう一度聞いても変わらない）。"""
    lines = [line for line in text.splitlines() if line.strip()]
    return bool(lines) and all(_NOTHING.fullmatch(line.strip()) for line in lines)


def loses(gone: str, kept: str) -> bool:
    """gone を消すと、kept に無い数値が一覧から消えるか。年と「1 件・1 申請」の 1 は、文の中身の数値と見ない。"""
    have = {v for v, _, _ in rm.figures(rm.normal(kept))} | rm.counted(rm.normal(gone))
    return any(v not in have and v != 1 and u != "年" for v, u, _ in rm.figures(rm.normal(gone)))


def _repeats(text: str, points: Iterable[Point], other: str, theirs: Iterable[Point]) -> bool:
    """同じ資料の同じ文を指して、同じことを言う行か。"""
    if not {p for p in points if p[1]} & set(theirs):
        return False
    a, b = _terms(text), _terms(other)
    return len(a & b) >= SAME * min(len(a), len(b)) and not loses(text, other)


_FORM = re.compile(r"(?P<who>[^はがを、。]{1,20}?)の(?P<what>[^は、。]{2,30})は、?(?P<value>[^、。]*\d[^、。]*?)(?P<end>です|である|だ)?。?")


def _series(rows: list[tuple[str, list[Point]]]) -> list[tuple[str, list[Point]]]:
    """1 件の資料の表から「A市の補助金は最大120万円です。」「B市の…」と 1 つずつ書いた行を、「補助金は、A市が最大120万円、B市が…です。」の 1 行にする。
    言葉は元の行の物だけを使い、出典はまとめた行の物を全部付ける（支えるかは、ほかの行と同じく照合が見る）。"""
    groups: dict[tuple, list[int]] = {}
    forms = [_FORM.fullmatch(text) for text, _ in rows]
    for i, m in enumerate(forms):
        if m and len(of := {n for n, _ in rows[i][1]}) == 1:
            groups.setdefault((*of, m["what"], re.sub(r"[\d.,]+", "0", m["value"]), m["end"]), []).append(i)
    out: list[tuple[str, list[Point]] | None] = list(rows)
    for (_, what, _, end), at in groups.items():
        if len(at) < SERIES:
            continue
        told = at[:SERIES_MOST]
        listed = "、".join(f"{forms[i]['who']}が{forms[i]['value']}" for i in told) + "など" * (len(at) > len(told))
        out[at[0]] = (f"{what}は、{listed}{end or ''}。", list(dict.fromkeys(p for i in told for p in rows[i][1])))
        for i in at[1:]:
            out[i] = None
    return [row for row in out if row]


def fit(rows: list[tuple[str, list[Point]]], written: list[tuple[str, list[Point]]], each: int = 1) -> tuple[list[tuple[str, list[Point]]], int, int]:
    """(載せる行, ほかの観点と同じなので除いた行の数, 上限で除いた行の数)。written はほかの観点に書けた行、each は書き手に頼んだ 1 件の資料の行の数。
    上限を超えたら、どの資料からも 1 行ずつ取り、次に、ほかの行に無い語と数値の多い行から取る。並びは元のまま。"""
    fresh: list[tuple[str, list[Point]]] = []
    again = 0
    for text, points in rows:
        if any(_repeats(text, points, *w) for w in written):
            again += 1
        elif not any(_repeats(text, points, *f) for f in fresh):
            fresh.append((text, points))
    fresh = [row for row in fresh if not _NO_RESULT.search(row[0])] or fresh
    fresh = _series(fresh)
    used = Counter(t for text, _ in [*written, *fresh] for t in _terms(text))
    worth = [sum(used[t] == 1 for t in _terms(text)) + 2 * len(rm.figures(rm.normal(text))) for text, _ in fresh]
    turn: dict[int, int] = {}      # その資料の中で何番目に具体的か
    count: dict[int, int] = {}
    for i in sorted(range(len(fresh)), key=lambda i: (-worth[i], i)):
        source = fresh[i][1][0][0]
        turn[i] = count[source] = count.get(source, 0) + 1
    allowed = [i for i in range(len(fresh)) if turn[i] <= max(PER_SOURCE, each)]
    chosen = sorted(allowed, key=lambda i: (turn[i], -worth[i], i))[:MOST]
    return [fresh[i] for i in sorted(chosen)], again, len(fresh) - len(chosen)
