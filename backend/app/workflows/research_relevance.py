"""Deep Research 段 2: 学術系の検索の切り分け・出典の「出所の質 × 問いとの関連」の並び・検索語の重複除去
（設定 dr_search の中。docs/PLAN-deepresearch-product-level.md・調査 2026-12-06）。

測定で悪化した主因: 学術系（arXiv・Crossref・EuropePMC）が、実務の問いでも無関係な論文を大量に拾い、「一次」として並びの先頭に出した。
- 学術系の検索は、問いが学術の物（論文・研究の種類・メタ分析など）のときだけ使う。語の規則だけ（LLM なし）。
- 並び: 質の重み（一次 1.0・二次 0.8・低 0.4）× 問いとの関連（0〜1）。関連は手元の reranker（rag の再ランク・GPU の ruri）、
  使えなければ埋め込みの類似、それも無ければ語の一致（research_tools.lexical_scores）。再発明せず research_tools.rerank_scores を使う。
- 検索語の重複: 埋め込みの類似（無ければ語の集合の重なり）で、既に使った検索語とほぼ同じものを除く。
"""
from __future__ import annotations

import math
import re
from collections.abc import Awaitable, Callable

Embed = Callable[[list[str]], Awaitable[list[list[float]]]]

# 学術の物を問う語（論文・研究の種類・学術の手法）。「研究」だけでは実務の問い（「研究開発」など）に当たるので、種類を示す語に絞る
ACADEMIC_RE = re.compile(
    r"論文|学術|先行研究|文献|査読|メタ分析|メタアナリシス|系統的レビュー|システマティックレビュー|サーベイ|臨床試験|ランダム化|無作為化|"
    r"研究動向|研究の動向|学会|プレプリント|被引用|エビデンスレベル|"
    r"\bpapers?\b|\barxiv\b|\bpubmed\b|\bpeer[- ]review|meta-?analys[ie]s|systematic review|literature review|\bsurvey of\b|"
    r"randomi[sz]ed|clinical trial|\bcohort\b|\bpreprints?\b|state of the art|\bscholarly\b|\bacademic\b|\bjournal\b|\bRCTs?\b|\bdoi\b", re.I)

QUALITY_WEIGHT = {"primary": 1.0, "secondary": 0.8, "low": 0.4}
TEXT_CHARS = 600
DUP_COSINE = 0.9          # 埋め込みで同じ検索語とみなす類似
DUP_JACCARD = 0.8         # 埋め込みが無いとき、語の集合の重なりで同じとみなす値


def is_academic_question(query: str) -> bool:
    """問いが学術の物（論文・研究の種類など）か。語の規則だけ。URL だけの問いは学術ではない。"""
    return bool(ACADEMIC_RE.search(str(query or "")))


def _cos(a: list[float], b: list[float]) -> float:
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(x * x for x in b))
    return sum(x * y for x, y in zip(a, b)) / (na * nb) if na and nb else 0.0


def _unit(values: list[float]) -> list[float]:
    """0〜1 へ（最小＝0・最大＝1。全部同じなら 0.5）。"""
    if not values:
        return []
    low, high = min(values), max(values)
    if high - low < 1e-9:
        return [0.5] * len(values)
    return [(v - low) / (high - low) for v in values]


def _text_of(source: dict) -> str:
    return f"{source.get('title', '')}\n{str(source.get('snippet') or '')[:TEXT_CHARS]}"


async def relevance(query: str, sources: list[dict], embed: Embed | None = None, ranker=None) -> tuple[list[float], str]:
    """各資料の「問いとの関連」（0〜1）と、使った方法（reranker・embedding・lexical）。"""
    from app.workflows import research_tools as rt

    if not sources:
        return [], "none"
    texts = [_text_of(s) for s in sources]
    scores = await (ranker or rt.rerank_scores)(query, texts, len(texts)) if len(texts) > 1 else None
    if scores is not None and len(scores) == len(texts):
        return _unit([float(x) for x in scores]), "reranker"
    if embed is not None:
        try:
            vecs = await embed([query[:600]] + texts)
            if len(vecs) == len(texts) + 1:
                return _unit([_cos(vecs[0], v) for v in vecs[1:]]), "embedding"
        except Exception:  # noqa: BLE001  埋め込みが使えなければ語の一致へ
            pass
    return _unit(rt.lexical_scores(texts, query)), "lexical"


def rank_key(source: dict) -> float:
    """並びの値（大きいほど先）: 質の重み × 関連。関連が未計算なら質だけ。"""
    return QUALITY_WEIGHT.get(str(source.get("quality") or ""), 0.8) * float(source.get("relevance", 1.0))


async def rank(query: str, sources: list[dict], embed: Embed | None = None, ranker=None) -> str:
    """sources の質の印（quality）と関連（relevance）を付け、方法を返す。並べ替えは呼び出し側（rank_key）。"""
    from app.workflows.research_source_quality import apply_quality

    apply_quality(sources)
    scores, method = await relevance(query, sources, embed, ranker)
    for source, score in zip(sources, scores):
        source["relevance"] = round(score, 3)
    return method


def _terms(text: str) -> set[str]:
    from app.workflows import research_tools as rt

    return set(rt.tokens_of(text))


def is_japanese(text: str) -> bool:
    return bool(re.search(r"[ぁ-ゖァ-ヺ一-龥々]", text))


def same_words(a: str, b: str, limit: float = DUP_JACCARD) -> bool:
    """語の重なりで、ほぼ同じ検索語か。"""
    left, right = ({*_terms(x), *(w for w in x.split() if len(w) == 1)} for x in (a, b))      # 1 字の語（窓・床）も数える
    return bool(left and right) and len(left & right) / len(left | right) >= limit


async def dedupe_queries(candidates: list[str], history: list[tuple[str, list[float] | None]], embed: Embed | None = None) -> tuple[list[str], int]:
    """候補の検索語から、既に使った検索語（history＝[(文字列, ベクトルか None)]）や候補どうしと意味がほぼ同じものを除く。
    日本語の検索語とその英訳は、意味が同じでも別物とする（返る資料がほぼ重ならない。2026-12-25 実測: 日英で 71 → 130 ドメイン）。
    history へ採った検索語を足す。返り値は (残した検索語, 除いた数)。"""
    if not candidates:
        return [], 0
    vecs: list[list[float]] | None = None
    if embed is not None:
        try:
            got = await embed(list(candidates))
            if len(got) == len(candidates):
                vecs = got
        except Exception:  # noqa: BLE001
            vecs = None
    kept: list[str] = []
    dropped = 0
    for i, text in enumerate(candidates):
        vec = vecs[i] if vecs else None
        same = False
        for old_text, old_vec in history:
            if is_japanese(text) != is_japanese(old_text):
                continue
            same = _cos(vec, old_vec) >= DUP_COSINE if vec is not None and old_vec is not None else same_words(text, old_text)
            if same:
                break
        if same:
            dropped += 1
            continue
        kept.append(text)
        history.append((text, vec))
    return kept, dropped
