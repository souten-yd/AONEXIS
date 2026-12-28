"""どこを探すか（設計: docs/design-research-renewal.md §4）。問いの種類から、検索元と検索語の組を決める。通信はしない。

- 毎回: 一般検索を、日本語・英語・それぞれの言い換え・観点ごとに 1 本ずつ。
- 日本の制度・実務: site:go.jp を 1 本足す（30 件中 26 件は、ほかの日本語の検索に出なかった）。
- 技術: GitHub・Hacker News・OpenAlex（1 年以内）。学術: OpenAlex・Europe PMC・arXiv（句）。新しい動き: OpenAlex（1 年以内）・arXiv（句）。
専用の検索元を全部の問いに投げると雑音が増える（2026-12-25 実測）ので、種類に合う物だけにする。並びが問いに合わない検索元（GATED）の結果は、対象の語で関門を付ける。
"""
from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from app.workflows.research_common_words import EN_LINK
from app.workflows.research_outline import Outline, distinct, same_query
from app.workflows.research_relevance import is_japanese

Search = Callable[[str, int], Awaitable[list[dict]]]
SearchFrom = Callable[[str, str, int], Awaitable[list[dict]]]

WEB_RESULTS, PAPER_RESULTS, LOCAL_RESULTS = 10, 8, 12
SCARCE = 8             # 1 周目がこれより少なければ、少ない枠とみなす
WEB_ROOM = (12, 6)      # 1 周目と 2 周目の一般検索の本数の上限。SearXNG の無い機械（DuckDuckGo だけ）では research_tools.DUCK_ROOM まで減らす
LOCAL = ("rag", "knowledge", "local_code", "patent", "market")      # 渡された専用の検索の関数が受け持つ情報源
OWN = ("rag", "knowledge", "local_code")      # そのうち、この機械の中だけを探す物（検索語が外へ出ない）
# 検索元 → 利用者が選ぶ情報源の名前。選ばれていない物へは問い合わせない
NEEDS = {"web": "web", "hackernews": "web", "github": "github", "openalex": "academic", "openalex_recent": "academic",
         "arxiv": "academic", "europepmc": "academic", **{name: name for name in LOCAL}}
BY_KIND = {
    "tech": ("github", "hackernews", "openalex_recent"),
    "academic": ("openalex", "europepmc", "arxiv"),
    "new": ("openalex_recent", "arxiv"),
}
# 結果を on_topic で絞る検索元。採点済みの材料で、有用の割合が GitHub 37→55%・Europe PMC 30→61% になった（OpenAlex は有用な物も半分落ちるので絞らない）
GATED = ("github", "hackernews", "europepmc")
ONLY_PAPERS = ("openalex", "arxiv", "europepmc")      # 情報源を論文だけにしたときの組


@dataclass(frozen=True)
class Ask:
    """検索 1 本。aspect は観点の番号（0 始まり）で、-1 は問い全体。"""
    source: str
    query: str
    limit: int = WEB_RESULTS
    aspect: int = -1


def _quoted(phrases: list[str]) -> str:
    return " ".join(f'"{p}"' for p in phrases)


def _papers(outline: Outline, names: tuple[str, ...] | list[str]) -> list[Ask]:
    """論文・コードの検索元は、文でなく短い英語の句で引く。全部の語を含む物だけを返す相手が多いので、対象の名前＋性質の 1 語までにする。"""
    if not outline.phrases:
        return []
    words = " ".join([outline.phrases[0], *(w for p in outline.phrases[1:2] for w in p.split()[:1])])
    return [Ask(name, {"arxiv": _quoted(outline.phrases[:2]), "openalex": (outline.en or [words])[0]}.get(name, words), PAPER_RESULTS) for name in names]


def first_asks(outline: Outline, allowed: list[str] | set[str], room: int = WEB_ROOM[0]) -> list[Ask]:
    """1 周目に頼む検索。allowed は利用者が選んだ情報源（秘密の会話・守る資料では、手元の物だけが来る）。並びは大事な順。"""
    asks: list[Ask] = []
    if "web" in allowed:
        only_ja = room < SCARCE and bool(outline.ja) and set(outline.kinds) <= {"jp_rules", "general"} and "jp_rules" in outline.kinds
        whole = [*outline.ja[:1], *([] if only_ja else outline.en[:1])]      # 日本の制度の問いでは、少ない枠を英語の検索に使わない
        again = [*outline.ja[1:2], *outline.en[1:2], *(outline.en[:1] if only_ja else [])]
        gov = [f"{outline.ja[0]} site:go.jp"] if "jp_rules" in outline.kinds and outline.ja else []
        keep = distinct([*whole, *(a.query for a in outline.aspects), *again])
        # 観点の検索語が問い全体の物とほぼ同じなら、1 本にまとめて観点の番号を付ける
        owner = {q: next((i for i, a in enumerate(outline.aspects) if same_query(a.query, q)), -1) for q in keep}
        # 枠が足りないときは、言い換え・後ろの観点の順に落とす。落とした観点は 2 周目の先頭で引く（flow の unasked）。
        # 言い換えを残していたら、観点の半分が一度も引かれず、章が空になった（2026-12-25 の睡眠の問い）
        web = [Ask("web", q, WEB_RESULTS, owner[q]) for q in keep[:max(room - len(gov), len(whole))]]
        asks += [*web[:2], *(Ask("web", q) for q in gov), *web[2:]]
    names = list(dict.fromkeys(n for kind in outline.kinds for n in BY_KIND.get(kind, ())))
    if "openalex" in names:      # 同じ相手に 2 本投げない（1 日の枠を回線で分け合う）
        names = [n for n in names if n != "openalex_recent"]
    if "web" not in allowed and "academic" in allowed:
        names = list(dict.fromkeys([*names, *ONLY_PAPERS]))
        asks += [Ask("openalex", a.query, PAPER_RESULTS, i) for i, a in enumerate(outline.aspects) if not is_japanese(a.query)][:3]
    asks += _papers(outline, names)
    only_local = not {NEEDS[name] for name in ("web", *ONLY_PAPERS, "github")} & set(allowed)      # 手元だけの調べでは、観点ごとに引く
    near = outline.aspects[:None if only_local else 2]
    for name in LOCAL:
        if name in OWN:      # 計画の検索語は英語になることがある。手元の物は、問いの言葉そのものと、観点の名前でも探す
            queries = [(-1, outline.question[:300]), *((i, f"{a.name} {a.query}") for i, a in enumerate(near))]
        else:
            queries = [*((-1, q) for q in outline.ja[:1] or outline.en[:1]), *((i, a.query) for i, a in enumerate(near))]
        asks += [Ask(name, q, LOCAL_RESULTS if only_local else 5, i) for i, q in queries]
    return [a for a in dict.fromkeys(asks) if NEEDS[a.source] in allowed]


def next_asks(outline: Outline, wanted: list[tuple[str, int]], allowed: list[str] | set[str], asked: list[str], room: int = WEB_ROOM[1]) -> list[Ask]:
    """2 周目に頼む検索。wanted は（検索語, 観点の番号）で、大事な順。asked は 1 周目までに使った検索語。"""
    owner = {q: i for q, i in reversed(wanted)}
    queries = distinct([q for q, _ in wanted], asked)
    out = [Ask("web", q, WEB_RESULTS, owner[q]) for q in queries[:room]]
    paper = "openalex" if "academic" in outline.kinds or "web" not in allowed else "openalex_recent" if "new" in outline.kinds else ""
    if paper:
        out += [Ask(paper, q, PAPER_RESULTS, owner[q]) for q in queries if not is_japanese(q)][:1 if "web" in allowed else 3]
    out += [Ask(name, q, 5, owner[q]) for name in LOCAL for q in queries[:2]]
    return [a for a in out if NEEDS[a.source] in allowed]


# A bounded fallback, not a primary-source classifier. This cap counts proposed
# searches (not provider HTTP attempts); Gatherer still accounts every dispatch.
PRIMARY_EXTRA_TOTAL, PRIMARY_EXTRA_ROUND = 4, 2


def primary_asks(outline: Outline, allowed: list[str], searches: list[dict], *, room: int) -> list[Ask]:
    """Seek a possible original only from the public plan, never retrieved text.

    The caller has already filtered allowed providers. Results must not be
    taken as original-source evidence without separate edition/facet proof.
    """
    if room <= 0 or not ({"web", "academic"} & set(allowed)):
        return []
    def norm(value: str) -> str:
        return " ".join(value.casefold().split())
    used = {(s["provider"], norm(s["query"])) for s in searches}
    out: list[Ask] = []
    for alternative in (False, True):
        for aspect, item in enumerate(outline.aspects):
            base = " ".join(item.query.split())
            if not base:
                continue
            japanese = is_japanese(base)
            # An unused aspect query in a scholarly index is worth trying
            # before adding vocabulary to the user's search.
            if "web" in allowed:
                provider = "web"
                suffix = ("原典 公式資料" if japanese else "original source") if not alternative else ("一次資料 原著" if japanese else "original study")
                query = f"{base} {suffix}"
            elif japanese:
                continue
            else:
                provider = "openalex"
                query = f"{base} original study" if alternative else base
            key = (provider, norm(query))
            if len(query) > 120 or key in used:
                continue
            out.append(Ask(provider, query, WEB_RESULTS if provider == "web" else PAPER_RESULTS, aspect))
            used.add(key)
            if len(out) >= room:
                return out
    return out


def _stems(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", re.sub(r"['’]s\b", "", text.casefold()))
    return {w[:-3] + "y" if w.endswith("ies") else w.removesuffix("s") for w in words if len(w) > 1 and w not in EN_LINK}


def on_topic(outline: Outline, item: dict) -> bool:
    """題名と抜き書きに、対象の名前（2 語まで）と、知りたい性質の語のどれかがあるか。英語の句が無ければ絞らない。"""
    if not outline.phrases:
        return True
    subject = _stems(outline.phrases[0])
    nature = _stems(" ".join([*outline.phrases[1:], *outline.en])) - subject
    have = _stems(f"{item.get('title') or ''} {item.get('snippet') or ''}")
    return len(subject & have) >= min(2, len(subject)) and (not nature or bool(nature & have))


def searcher(web: Search, special: SearchFrom | None = None, outline: Outline | None = None) -> SearchFrom:
    """検索元の名前で呼び分ける関数を作る。どれも既にある入口（秘密の会話で止まり、内部アドレスを断つ）を通る。
    web は一般検索、special は手元の資料・特許・市場（LOCAL）の検索。outline を渡すと、GATED の検索元の無関係な結果を落とす。"""
    async def search(source: str, query: str, limit: int) -> list[dict]:
        if source == "web":
            return await web(query, limit)
        if source in LOCAL:
            return await special(source, query, limit) if special else []
        from app.workflows import external_search

        found = await external_search.search(source, query, limit)
        return [x for x in found if outline is None or source not in GATED or on_topic(outline, x)]
    return search
