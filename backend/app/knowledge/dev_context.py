"""開発の依頼に、第二の脳（Noesis・Knowledge）の関連する知識と検証の基準を足す共通の部品（S4・docs/PLAN-sim-knowledge.md §8）。

汎用の部品（2026-12-12 利用者「シュミレーションというワード固定とかはやめてね」）:
- 決まった言葉・分野で発動させない。依頼の文をそのまま既存の串刺し検索（unified_search.search。新しい検索の道は作らない）へ通して候補を集め、
  **依頼の文と候補の近さ（絶対の値）**だけで選ぶ。語の表・正規表現・分野の分岐は持たない。近いものが無ければ何も足さない。
  近さは既存の reranker（GPU の ruri。unified_search の並べ直しと同じ rt.rerank_scores）の点数と、既存の埋め込み（bge-m3。context.query_vector）の
  コサイン。検索の順位・順位から作る点（score.final）は「相対」で、何を問われても 1 位が出るので選ぶ基準に使わない（2026-12-12 の本番の測定で、
  無関係な依頼にも上位が付き、本当に近い物が他に負けた）。
- 守りは持たない。秘密（アイデア・案件・規格）の扱いは unified_search の consumer・federated.noesis_allowed・会話の鍵に任せる
  （この部品は呼び出し側の consumer をそのまま渡し、返ってきた物だけを使う）。
- 種類の見分けは文書の ident の形（`simbench:<id>`＝ベンチマーク・`simref:…`＝参照の実装の索引）だけ。依頼の語は見ない。

出力は (a) 担い手に渡す文（「関連する知識」「完了の条件」）と (b) 構造化した結果。検索が失敗・遅いときは空で続ける（依頼を止めない）。
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from functools import lru_cache

from app.knowledge import material_kinds

logger = logging.getLogger("control_deck.knowledge.dev_context")

BENCH_PREFIX = "simbench:"
REF_PREFIX = "simref:"
# 概念・理論・参照の実装・ベンチマークは Noesis の一般・論文・本・調査の文書。ニュース・特許・規格は探さない（開発の依頼の知識ではなく、守る資料も避ける）
SEARCH_TYPES = ("general", "paper", "book", "research") + material_kinds.NOESIS_IDS      # 講座・参照コード・ベンチマークは「一般」とは別の type（material_kinds。2026-12-13）
QUERY_CHARS = 400            # 検索へ渡す依頼の長さ（Noesis の問いの上限は 500）
SEARCH_TIMEOUT_S = 4.0       # 候補の検索全体の上限

# 近さ（物差し: tests/fixtures/dev_context_cases.json を ./deck.sh devctx eval で測って決めた。根拠は docs/PLAN-sim-knowledge.md §8）
# - RERANK_HIGH: reranker の点がこれ以上なら選ぶ。普通の開発の依頼 10 件の最大が 0.0030 なので、その上の 0.004。
# - RERANK_LOW・EMBED_MIN: 文の言い方が「作って」のとき、近い文書でも reranker の点が 0.001〜0.003 に下がる（センサレス・弱め界磁・back-EMF の依頼）。
#   reranker が最低限（0.001）を超え、かつ埋め込みのコサインが 0.74 以上のものだけ足す。普通の依頼の埋め込みの最大は 0.73（reranker は同時に 0.0005 前後）で、
#   2 つの条件を両方満たしたものは無かった。
RERANK_HIGH = 0.004
RERANK_LOW = 0.001
EMBED_MIN = 0.74
CANDIDATES = 150             # 検索から取る候補の数（federated.DOC_CANDIDATES_MAX）。Noesis の行の順位は分野ごとで関連の順ではないので、全部を測り直す
NOESIS_WAIT_S = 1.5          # Noesis の候補を待つ上限（unified_search の既定 0.4 秒だと語ごとの検索が間に合わない）
TOTAL_TIMEOUT_S = 8.0        # 検索＋測り直しの全体の上限（reranker の初回の読み込みで 4〜5 秒かかることがある）
EMBED_CACHE_MAX = 4000
MAX_REFS = 3                 # 参照の実装の索引
MAX_DOCS = 3                 # 概念・理論・ほかの文書（ベンチマークの reference を含む）
MAX_BENCH = 2                # 完了の条件にするベンチマーク（verified だけ）
MAX_CHARS = 2500             # 担い手へ渡す文の上限
EXCERPT = 90

READ_ONLY_NOTE = "読んで学ぶだけ。アプリへ写さない"
UNCHECKED_NOTE = "区分を確認できないため、読むだけとして扱う（写さない）"
KNOWLEDGE_HEAD = "## 関連する知識（第二の脳）"
CONDITION_HEAD = "## 検証の候補（完了の条件）"


@dataclass
class Pick:
    ident: str
    title: str
    kind: str                    # benchmark / code_ref / doc
    score: float
    ref: str = ""
    copy_class: str = ""         # code_ref: copyable / read_only / ""（確認できない）
    status: str = ""             # benchmark: verified / reference / ""（目録に無い）
    excerpt: str = ""

    def as_dict(self) -> dict:
        return {"ident": self.ident, "title": self.title, "kind": self.kind, "score": round(self.score, 5), "ref": self.ref,
                "copy_class": self.copy_class, "status": self.status}


@dataclass
class DevContext:
    knowledge: list[Pick] = field(default_factory=list)       # 参照の実装・概念・理論・reference のベンチマーク
    conditions: list[Pick] = field(default_factory=list)      # verified のベンチマークだけ
    knowledge_text: str = ""
    conditions_text: str = ""
    took_ms: float = 0.0
    candidates: int = 0
    state: str = "empty"                                      # ok / empty / no_rerank（reranker が使えず測れない）/ failed / timeout

    @property
    def text(self) -> str:
        """担い手へ渡す文。何も無ければ空。"""
        return "\n\n".join(t for t in (self.knowledge_text, self.conditions_text) if t)

    def as_dict(self) -> dict:
        return {"state": self.state, "took_ms": round(self.took_ms, 1), "chars": len(self.text), "candidates": self.candidates,
                "knowledge": [p.as_dict() for p in self.knowledge], "conditions": [p.as_dict() for p in self.conditions]}


@lru_cache(maxsize=1)
def _manifest() -> dict[str, str]:
    """repo → copy_class（写しの MANIFEST.csv が正。simbench/refs.py）。写しが無い環境は空。"""
    try:
        from app.simbench import refs

        return {repo: str(row.get("copy_class") or "") for repo, row in refs.load_manifest().items()}
    except Exception:  # noqa: BLE001 - 写しが無くても動く（区分は「読むだけ」へ倒す）
        return {}


def _copy_class(ident: str, text: str) -> str:
    """`simref:<owner>/<repo>:<path>` の区分。文書の注記（先頭の「読んで学ぶだけ」）が見えれば read_only を優先。確認できなければ空。"""
    if READ_ONLY_NOTE in text:
        return "read_only"
    repo = ident[len(REF_PREFIX):].split(":", 1)[0]
    return _manifest().get(repo, "")


def _benchmark_status(ident: str):
    """`simbench:<id>` → ベンチマークの定義（目録 simbench.catalog）。無ければ None。"""
    from app.simbench import catalog

    try:
        return catalog.get(ident[len(BENCH_PREFIX):])
    except (KeyError, ValueError):
        return None
    except Exception:  # noqa: BLE001 - 目録が壊れていても依頼は止めない
        logger.warning("ベンチマークの目録を読めません", exc_info=True)
        return None


def _clip(text: str, n: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _text_of(it: dict) -> str:
    return f"{it.get('title') or ''}\n{it.get('excerpt') or ''}"[:700]


def close_enough(rerank: float | None, embed: float | None) -> bool:
    """依頼の文に絶対の値で近いか。reranker の点が高いか、reranker が最低限で埋め込みも近いか。"""
    if rerank is None:
        return False
    return rerank >= RERANK_HIGH or (rerank >= RERANK_LOW and embed is not None and embed >= EMBED_MIN)


def select(items: list[dict], scores: dict[int, tuple[float | None, float | None]]) -> tuple[list[Pick], list[Pick]]:
    """候補から (知識, 完了の条件) を選ぶ。scores[i]＝(reranker の点, 埋め込みのコサイン)。近さの絶対の値だけで選び、依頼の語は見ない。"""
    refs: list[Pick] = []
    docs: list[Pick] = []
    bench: list[Pick] = []
    order = sorted((i for i in range(len(items)) if close_enough(*scores.get(i, (None, None)))), key=lambda i: -(scores[i][0] or 0.0))
    for i in order:
        it = items[i]
        ident = str(it.get("ident") or "")
        base = dict(ident=ident, title=_clip(it.get("title"), 80), score=float(scores[i][0] or 0.0), ref=str(it.get("ref") or ""), excerpt=_clip(it.get("excerpt"), EXCERPT))
        if ident.startswith(BENCH_PREFIX):
            b = _benchmark_status(ident)
            status = b.status if b is not None else ""
            pick = Pick(kind="benchmark", status=status, **base)
            if status == "verified" and len(bench) < MAX_BENCH:
                bench.append(pick)
            elif status != "verified" and len(docs) < MAX_DOCS:
                docs.append(pick)           # reference（または目録に無い）は参考として知識の欄にだけ出す
        elif ident.startswith(REF_PREFIX):
            if len(refs) < MAX_REFS:
                refs.append(Pick(kind="code_ref", copy_class=_copy_class(ident, str(it.get("excerpt") or "") + str(it.get("title") or "")), **base))
        elif len(docs) < MAX_DOCS:
            docs.append(Pick(kind="doc", **base))
    return refs + docs, bench


def _line(p: Pick) -> str:
    tag = f" `{p.ident}`" if p.ident else ""
    tail = f" — {p.excerpt}" if p.excerpt else ""
    if p.kind == "code_ref":
        tail = ""                    # 参照の実装の抜粋は索引の見出しの断片で読みにくい。題と区分で足りる（中身は ident で読む）
        if p.copy_class == "copyable":
            kind = "参照の実装（ライセンス上、写してよい）"
        else:
            kind = "参照の実装（読んで学ぶだけ・写さない）"
            if not p.copy_class:
                tail += f"（{UNCHECKED_NOTE}）"
        return f"- {kind}{tag}: {p.title}{tail}"
    if p.kind == "benchmark":
        return f"- 参考のベンチマーク（検証の基準が未確認。合否には使わない）{tag}: {p.title}"
    return f"- 概念・文書{tag}: {p.title}{tail}"


def _condition_line(p: Pick) -> str:
    b = _benchmark_status(p.ident)
    bid = p.ident[len(BENCH_PREFIX):]
    names = "・".join(q.name for q in b.quantities[:4]) if b is not None else ""
    return (f"- `{p.ident}`: {p.title}（比べる量: {names or '定義を参照'}）。結果を JSON にして "
            f"`./deck.sh simbench judge {bid} <結果の JSON>` を通し、全体が pass になること")


def render(knowledge: list[Pick], conditions: list[Pick], limit: int = MAX_CHARS) -> tuple[str, str]:
    """(知識の文, 完了の条件の文)。合わせて limit 字まで。条件を先に確保し、知識は入る分だけ（末尾から落とす）。"""
    cond = ""
    if conditions:
        cond = CONDITION_HEAD + "\n" + "\n".join(
            ["依頼の文に近い検証用の問題です（verified＝一次の出典または解析解で基準値を確かめたもの）。"
             "依頼の対象と同じ問題なら、その合格を完了の条件にしてください。対象が違う問題（似ているが形・方式が違うなど）なら使わず、使わない理由を 1 行で書いてください。"
             "（近さで選んだ候補で、依頼に当てはまるとは限りません。2026-12-12 司令塔の確認: マイクロストリップの依頼に同軸線路が近く出た）"] + [_condition_line(p) for p in conditions])
        if len(cond) > limit:
            cond = cond[:limit - 1] + "…"
    know = ""
    if knowledge:
        head = KNOWLEDGE_HEAD + "\n依頼の文に点数が近かった文書（第二の脳）。使うときは出典の ident を示してください。\n"
        room = limit - len(cond) - 2
        lines: list[str] = []
        for p in knowledge:
            line = _line(p)
            if len(head) + len("\n".join(lines + [line])) > room:
                break
            lines.append(line)
        if lines:
            know = head + "\n".join(lines)
    return know, cond


_vec_cache: dict[str, list[float]] = {}


async def _embed(text: str):
    """既存の埋め込み（context.query_vector）。同じ文は覚える（文書の題・抜粋は毎回同じ）。使えなければ None。"""
    if text in _vec_cache:
        return _vec_cache[text]
    from app.knowledge import context

    vec, _model = await context.query_vector(text)
    if vec is None:
        return None
    if len(_vec_cache) >= EMBED_CACHE_MAX:
        _vec_cache.clear()
    _vec_cache[text] = [float(x) for x in vec]
    return _vec_cache[text]


def _cosine(a, b) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na, nb = sum(x * x for x in a) ** 0.5, sum(y * y for y in b) ** 0.5
    return dot / (na * nb) if na and nb else 0.0


async def _rerank(query: str, texts: list[str]):
    from app.workflows import research_tools as rt

    return await rt.rerank_scores(query, texts, len(texts))


async def measure(query: str, items: list[dict], *, rerank_fn=None, embed_fn=None, timeout: float = 6.0) -> dict[int, tuple[float | None, float | None]]:
    """候補ごとの (reranker の点, 埋め込みのコサイン)。reranker が使えなければ空（何も選ばない）。埋め込みは reranker が最低限を超えた候補だけ測る。"""
    texts = [_text_of(it) for it in items]
    if not texts:
        return {}
    rr = await asyncio.wait_for((rerank_fn or _rerank)(query, texts), timeout)
    if not rr:
        return {}
    scores: dict[int, tuple[float | None, float | None]] = {i: (float(r), None) for i, r in enumerate(rr)}
    near = [i for i, (r, _) in scores.items() if RERANK_LOW <= (r or 0.0) < RERANK_HIGH]
    if near:
        embed = embed_fn or _embed
        qv = await embed(query)
        if qv is not None:
            vecs = await asyncio.gather(*(embed(texts[i]) for i in near))
            for i, v in zip(near, vecs):
                if v is not None:
                    scores[i] = (scores[i][0], _cosine(qv, v))
    return scores


async def build(task_text: str, *, consumer: str = "cloud", bound: tuple[str, ...] = (), search_fn=None, rerank_fn=None, embed_fn=None) -> DevContext:
    """依頼の文から DevContext を作る。失敗・遅い・近いものが無いときは空（依頼は止めない）。

    consumer・bound は呼び出し側の文脈（会話の鍵・モデルの行き先）。守りの判定は unified_search が行う。
    search_fn・rerank_fn・embed_fn は試験・評価の差し替え。
    """
    started = time.monotonic()
    query = " ".join(str(task_text or "").split())[:QUERY_CHARS]
    out = DevContext()
    if not query:
        return out
    try:
        from app.knowledge import unified_search

        params = unified_search.Params(q=query, types=SEARCH_TYPES, per_page=CANDIDATES, consumer=consumer, bound=tuple(bound),
                                       rerank=False, translate=False, noesis_kinds=("doc",), noesis_wait=NOESIS_WAIT_S)
        found = await asyncio.wait_for((search_fn or unified_search.search)(params), SEARCH_TIMEOUT_S)
        items = found.get("items") or []
        out.candidates = len(items)
        scores = await measure(query, items, rerank_fn=rerank_fn, embed_fn=embed_fn,
                               timeout=max(1.0, TOTAL_TIMEOUT_S - (time.monotonic() - started)))
        knowledge, conditions = select(items, scores)
        out.knowledge, out.conditions = knowledge, conditions
        out.knowledge_text, out.conditions_text = render(knowledge, conditions)
        out.state = "ok" if out.text else ("empty" if scores or not items else "no_rerank")
    except asyncio.TimeoutError:
        out.state = "timeout"
    except Exception as exc:  # noqa: BLE001 - 検索・並べ直しが失敗しても依頼は続ける
        out.state = "failed"
        logger.info("開発の文脈の検索に失敗しました（足さずに続けます）: %s", type(exc).__name__)
    out.took_ms = (time.monotonic() - started) * 1000
    logger.info("開発の文脈: state=%s took_ms=%.0f 候補=%d 知識=%d 条件=%d 字=%d", out.state, out.took_ms, out.candidates, len(out.knowledge), len(out.conditions), len(out.text))
    return out


def _append(existing: object, addition: str, limit: int = 6000) -> str:
    """利用者・AI が書いた欄は消さず、後ろに足す。足すと上限を超えるなら足さない。"""
    base = str(existing or "").strip()
    if not addition:
        return base
    merged = f"{base}\n\n{addition}" if base else addition
    return merged if len(merged) <= limit else base


def enrich_brief(fields: dict, ctx: DevContext) -> dict:
    """Nexarch の依頼書の欄へ足す（下書きなので利用者がカードで読んで直せる）。完了の条件→acceptance・関連する知識→background。
    既にある欄は消さず、後ろへ足す。足す物が無ければ同じ内容の写しを返す。"""
    out = dict(fields)
    if ctx.conditions_text:
        out["acceptance"] = _append(out.get("acceptance"), ctx.conditions_text.split("\n", 1)[1])
    if ctx.knowledge_text:
        out["background"] = _append(out.get("background"), ctx.knowledge_text)
    return out
