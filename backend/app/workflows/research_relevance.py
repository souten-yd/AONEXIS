"""検索語と問いの、語の決まり（LLM なし）: 学術の物を問うているか・日本語か・ほぼ同じ検索語か。

学術系の検索を実務の問いにも投げると、無関係な論文を大量に拾って「一次」として並びの先頭に出した（調査 2026-12-06）ので、問いの語で切り分ける。
"""
from __future__ import annotations

import re


# 学術の物を問う語（論文・研究の種類・学術の手法）。「研究」だけでは実務の問い（「研究開発」など）に当たるので、種類を示す語に絞る
ACADEMIC_RE = re.compile(
    r"論文|学術|先行研究|文献|査読|メタ分析|メタアナリシス|系統的レビュー|システマティックレビュー|サーベイ|臨床試験|ランダム化|無作為化|"
    r"研究動向|研究の動向|学会|プレプリント|被引用|エビデンスレベル|"
    r"\bpapers?\b|\barxiv\b|\bpubmed\b|\bpeer[- ]review|meta-?analys[ie]s|systematic review|literature review|\bsurvey of\b|"
    r"randomi[sz]ed|clinical trial|\bcohort\b|\bpreprints?\b|state of the art|\bscholarly\b|\bacademic\b|\bjournal\b|\bRCTs?\b|\bdoi\b", re.I)

DUP_JACCARD = 0.8         # 語の集合の重なりが、これ以上なら同じ検索語とみなす


def _terms(text: str) -> set[str]:
    from app.workflows import research_tools as rt

    return set(rt.tokens_of(text))


def is_japanese(text: str) -> bool:
    return bool(re.search(r"[ぁ-ゖァ-ヺ一-龥々]", text))


def same_words(a: str, b: str, limit: float = DUP_JACCARD) -> bool:
    """語の重なりで、ほぼ同じ検索語か。"""
    left, right = ({*_terms(x), *(w for w in x.split() if len(w) == 1)} for x in (a, b))      # 1 字の語（窓・床）も数える
    return bool(left and right) and len(left & right) / len(left | right) >= limit
