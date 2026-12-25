"""主張が、指された根拠の文だけで言い切れるかを決まりで見る（LLM を使わない。設計: docs/design-research-renewal.md §2.2 の 6）。

通すのは、根拠の文をほぼそのまま写した主張だけ。語・数値がそろっていても、主語の入れ替え・別の物の数値・落とした条件・打ち消しの違いは
語の数え上げでは分からないので、次のどれか 1 つでも外れたら「決まらない」と答えて LLM へ回す（誤りと決めつけもしない）。
- 主張の数値が、単位ごと全部ある  - 主張の名前・語が全部ある  - 語と数値の並ぶ順が同じ
- 並びの間に、主張に書いていない同じ単位の数値・多くの語が挟まっていない  - 打ち消し・条件・程度・見込みなどの言い方の種類が同じ
"""
from __future__ import annotations

import re
import unicodedata

# 言い方の種類。片方にしか無ければ、意味が変わっているかもしれない
_TONES = {
    "打ち消し": r"な(?:い|く|かっ|けれ)|ません|ず(?:に|、|。|$)|ぬ|不(?!動産)|未(?!来)|非(?!常)|無(?:し|い|く)|なし|以外|除[くいき]|\bnot?\b|n't|without|never|neither|none",
    "終わり": r"終了|終え|廃止|中止|停止|締め?切|打ち切|受付終|ended|closed|discontinu",
    "始まり": r"開始|始ま|始め|再開|受付中|募集中|公募中|start|launch",
    "増える": r"上昇|増[加え大額]|拡大|拡充|高騰|向上|上が|高ま|改善|伸び|値上|increas|improv|rais",
    "減る": r"低下|減[少ら額り]|下落|縮小|削減|下が|値下|抑[え制]|短縮|decreas|reduc|lower|drop",
    "上の限り": r"最大|上限|最高|以下|未満|まで|以内|最長|up to|at most|maximum",
    "下の限り": r"最低|下限|最小|以上|超|最短|少なくとも|at least|minimum|more than|over",
    "およそ": r"約|程度|前後|およそ|ほぼ|概ね|目安|平均|roughly|about|approximately|average",
    "見込み": r"予定|見込|予測|目標|計画|想定|試算|推定|見通|方針|期待|予想|will|expect|forecast|target|plan|estimat|project",
    "条件": r"場合|とき|時[はに、]|条件|限[りるっ定]|のみ|だけ|なら|たら|れば|必須|対象|if\b|when\b|only|provided|unless",
    "言い切らない": r"可能性|かもしれ|考えられ|とみられ|恐れ|おそれ|らしい|とされ|という|いわれ|言われ|傾向|may\b|might|could|likely|suggest",
    "全部": r"すべて|全て|全部|必ず|常に|唯一|あらゆる|最も|もっとも|一番|all\b|every|always|most\b",
    "一部": r"一部|多く|ほとんど|大半|主に|など|等[がのはを]|some\b|many\b|mostly|several",
    "比べる": r"より|比べ|比較|対して|than\b|versus|\bvs\b|compared",
}
_TONE = {name: re.compile(rule, re.I) for name, rule in _TONES.items()}

_SCALE = {"千": 1e3, "万": 1e4, "億": 1e8, "兆": 1e12}
_FIGURE = re.compile(r"(\d+(?:\.\d+)?)([千万億兆]*)\s*([%℃°]|[a-zµμω]+(?:/[a-zµμω一-鿿]+)?|[一-鿿ァ-ヶ]{1,2}(?:/[a-z]+)?)?", re.I)
_LINK = re.compile(r"^\s*[~\-–〜から]+\s*\d")
_NAME = re.compile(r"[a-z][a-z0-9.+\-]*|[ァ-ヶー]+|[一-鿿々]+", re.I)      # 1 字の名前（国・県・A 社）も見る
SAME_SHARE = 0.75      # 主張の 2 字組のうち、根拠の文にもある割合
SPREAD = 1.3           # 主張の長さに対する、根拠の文の中での広がり
# 主張の側にだけあってもよい語（中身を変えない）
_FREE = {"現在", "時点", "年度", "一般", "一般的", "主要"}


def normal(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    text = re.sub(r"\*\*|[「」『』【】《》\"“”]", "", text)
    text = re.sub(r"(?<=\d),(?=\d{3})", "", text)
    text = re.sub(r"(?<=[ぁ-鿿\d])\s+(?=[ぁ-鿿])|(?<=[ぁ-鿿])\s+(?=\d)", "", text)      # PDF の「1 万 円」
    return re.sub(r"\s+", " ", text.replace("〜", "~").replace("～", "~"))


_COUNTED = re.compile(r"([^、。は]+(?:、[^、。は]+)+)の\d+(?:つ|種類|点|段階|層)")


def counted(text: str) -> set[float]:
    """「A、B、Cの3つ」の 3。並べた物を数えただけなので、資料に無くても誤りではなく、消えても情報は減らない。"""
    return {float(len(re.split(r"、|及び|および|と|・", m.group(1)))) for m in _COUNTED.finditer(text)}


def figures(text: str) -> list[tuple[float, str, int]]:
    """(値, 単位の頭, 位置) の一覧。範囲や移り変わり（110~260万円・13.9→12.1万円）の前の数には、後ろの位取りと単位を足す。text は normal() を通した物。"""
    found = [[float(m[1]), m[2], (m[3] or ""), m.start(), m.end()] for m in _FIGURE.finditer(text)]
    for left, right in zip(reversed(found[:-1]), reversed(found[1:])):
        if not left[1] and not left[2] and re.fullmatch(r"\s*[~\-–→]\s*", text[left[4]:right[3]]):
            left[1], left[2] = right[1], right[2]
    out = []
    for value, scale, unit, at, _ in found:
        for c in scale:
            value *= _SCALE[c]
        out.append((round(value, 6), unit[:1] if re.match(r"[一-鿿ァ-ヶ%℃°]", unit) else unit, at))
    return out


def tones(text: str) -> frozenset[str]:
    return frozenset(name for name, rule in _TONE.items() if rule.search(text))


def shown(value: float, unit: str) -> str:
    """人に見せる数値（1900000 円 → 190万円）。単位の頭だけの片仮名（トークンの「ト」）は出さない。"""
    unit = "" if re.fullmatch(r"[ァ-ヶ]", unit) else unit
    for size, name in ((1e12, "兆"), (1e8, "億"), (1e4, "万")):
        if value >= size:
            return f"{value / size:.10g}{name}{unit}"
    return f"{value:.10g}{unit}"


def missing_figures(claim: str, evidence: str) -> list[str]:
    """主張の数値のうち、根拠の文に（値と単位の頭が同じ物が）無い物。"""
    have = {(v, u) for v, u, _ in figures(normal(evidence))}
    loose = {v for v, _ in have}
    return [shown(v, u) for v, u, _ in figures(normal(claim)) if (v, u) not in have and not (not u and v in loose)]


def pairs(text: str) -> set[str]:
    text = re.sub(r"[\s、。，．,.!?()・:：]", "", text)
    return {text[i:i + 2] for i in range(len(text) - 1)}


def _walk(words: list[str], evidence: str, at: int) -> int | None:
    """words が evidence の at から、この順に出てくるか。最後の語の終わりの位置。"""
    for word in words:
        found = evidence.find(word, at)
        if found < 0:
            return None
        at = found + len(word)
    return at


def settled(claim: str, evidence: str) -> tuple[bool, str]:
    """(根拠の文だけで言い切れるか, 決まらなかった理由)。claim は出典の印を除いた文。"""
    c, e = normal(claim), normal(evidence)
    if len(c) < 12:
        return False, "短すぎる"
    if gone := missing_figures(claim, evidence):
        return False, f"数値が文に無い: {'、'.join(gone[:3])}"
    if odd := tones(c) ^ tones(e):
        return False, f"言い方が違う: {'、'.join(sorted(odd))}"
    own = pairs(c)
    if len(own & pairs(e)) < SAME_SHARE * len(own):
        return False, "書き方が違う"
    words = [m.group(0) for m in re.finditer(rf"{_NAME.pattern}|\d+(?:\.\d+)?", c) if m.group(0) not in _FREE]
    if gone := next((w for w in words if w not in e), None):
        return False, f"語が文に無い: {gone}"
    if len(words) < 3:
        return False, "手がかりが少ない"
    asked = {(v, u) for v, u, _ in figures(c)}
    units = {u for _, u in asked}
    others = [p for v, u, p in figures(e) if (v, u) not in asked and u in units]
    why = "並ぶ順が違う"
    for start in re.finditer(re.escape(words[0]), e):
        end = _walk(words, e, start.start())
        if end is None:
            break
        if end - start.start() > SPREAD * len(c) + 8:
            why = "語が離れている"
        elif any(start.start() <= p <= end for p in others):
            why = "同じ単位の別の数値が挟まっている"
        else:
            return True, ""
    return False, why
