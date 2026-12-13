"""串刺し検索の重み付け（2026-12-13）。LLM を呼ばず、掛け算だけで順位を整える 2 つの候補（どちらも既定は切。物差しで効くと測れたものだけ入にする）。

A. 新しさの減衰（recency）: 資料の種類ごとの半減期で、最終の点に係数を掛ける。ニュース・出来事は短め（調整用 60 問で 30 日より 90 日が良かった）、特許・論文は長く、講座・本・規格・
   ベンチマーク・参照の実装は減衰なし。床があるので古い資料は消えない。日付が無い候補は 1.0。
B. 問いの性格による種類の重み（intent_weights）: 問いの埋め込み（検索ですでに作ったもの）を、5 つの性格の見本の文の埋め込みと比べ、
   softmax で性格の重みを出して、資料の種類への係数にする。語の表で切り替えない（見本の文との近さだけ）。決め手が弱い問いは均等（係数 1.0）。
   性格→資料の種類の対応は INTENT_KINDS の 1 か所だけ（画面の分野の選択もこの表を読む）。
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import math

logger = logging.getLogger("control_deck.knowledge.search_weights")

# ---- 資料の種類（検索の type より細かい。Noesis の文書は ident の形で見分ける） ----
IDENT_KIND = (("ocw:", "lecture"), ("simbench:", "benchmark"), ("simref:", "code_ref"))


def material_kind(c) -> str:
    ident = str((c.row or {}).get("ident") or "")
    for prefix, kind in IDENT_KIND:
        if ident.startswith(prefix):
            return kind
    return c.type


# ---- A. 新しさ ----
HALF_LIFE_DAYS: dict[str, float] = {"news": 90.0, "event": 90.0, "thing": 365.0, "patent": 1095.0, "paper": 1095.0}   # 載っていない種類は減衰なし
RECENCY_FLOOR = 0.5


def _parse_day(value: str) -> dt.date | None:
    v = (value or "")[:10]
    try:
        parts = [int(x) for x in v.split("-")]
        return dt.date(parts[0], parts[1] if len(parts) > 1 else 1, parts[2] if len(parts) > 2 else 1)
    except (ValueError, IndexError):
        return None


def recency_factor(kind: str, date: str, today: dt.date | None = None, floor: float | None = None, half_lives: dict | None = None) -> float:
    hl = (half_lives or HALF_LIFE_DAYS).get(kind)
    if not hl:
        return 1.0
    d = _parse_day(date)
    if d is None:
        return 1.0
    age = max(0, ((today or dt.date.today()) - d).days)
    f = RECENCY_FLOOR if floor is None else floor
    return f + (1.0 - f) * 0.5 ** (age / hl)


# ---- B. 問いの性格 ----
INTENTS = ("theory", "implementation", "verification", "latest", "background")
INTENT_KINDS: dict[str, tuple[str, ...]] = {          # 性格 → その性格が求める資料の種類（1 か所。画面の分野の選択もここを読む）
    "theory": ("lecture", "book", "paper"),
    "implementation": ("code_ref",),
    "verification": ("benchmark",),
    "latest": ("news", "event"),
    "background": ("general", "thing"),
}
EXEMPLARS: dict[str, tuple[str, ...]] = {              # 「こういう問いはこういう資料を求める」例文（語の表ではない。分野を特定しない言い方で）
    "theory": (
        "この現象の原理と式の導出を、教科書や講義で理解したい",
        "モデルの支配方程式とその意味を基礎から学びたい",
        "なぜそうなるのかを数学的に説明した解説を読みたい",
        "この方式の理論的な背景と、式がどう導かれるかを知りたい",
        "derive the governing equations and understand the underlying theory",
        "explain the principle behind this method with the mathematics",
        "lecture notes that develop the theory from first principles",
    ),
    "implementation": (
        "これを実際に動くコードで実装したい。参考になるライブラリやソースはどこにある",
        "既存のコードでどう組んでいるか、実装例を見たい",
        "このアルゴリズムをプログラムに落とすときの書き方の見本がほしい",
        "オープンソースの実装で、コントローラや計算の中身を読める場所を探している",
        "where is an open source implementation I can read and reuse",
        "how do I write this in code, show a reference implementation",
        "a library or repository that implements this algorithm",
    ),
    "verification": (
        "自分の計算やモデルが正しいか照合するための基準値や標準問題がほしい",
        "シミュレーション結果を検算できる既知の解やベンチマークはあるか",
        "出力が合っているかを確かめるための正解データを探している",
        "解析解や公開の参照結果と比べて、結果の妥当性を検証したい",
        "reference solution to validate my simulation against",
        "benchmark problem with known results for verifying a solver",
        "ground truth data to check whether my result is correct",
    ),
    "latest": (
        "最近の発表や発売のニュース、直近の動きを知りたい",
        "今週どんな新製品や新しい研究成果が出たか",
        "企業が新しい発表をした、買収や提携や規制の最新の報道を知りたい",
        "先月から話題になっているあの件の続報はどうなったか",
        "what was announced recently, latest news and developments",
        "recent release or breaking update on this topic",
        "company announces new product, report says, sources say",
        "新製品の発売や新しい研究が報じられた件",
    ),
    "background": (
        "これは何か、概要と全体像をざっくり知りたい",
        "この分野の背景や用語の説明がほしい",
        "初めて聞いた言葉の意味を、ひとことで教えてほしい",
        "このツールやプロジェクトはどういうもので、何のために使うのか",
        "what is this and how does it work, a general overview",
        "introduction and background for a newcomer",
        "what is the difference between these two, explained simply",
    ),
}
TEMPERATURE = 0.1           # softmax の温度（見本との cos の差は 0.02 前後と小さい。調整用 60 問で決めた 2026-12-13）
MIN_GAP = 0.02              # 1 位と 2 位の重みの差がこれ未満なら均等に戻す（調整用では 0〜0.02 が最良。大きくすると効きが消える）
STRENGTH = 0.25             # 係数の振れ幅（one-hot のとき対応する種類は 1+4S、ほかの対応表の種類は 1-S。MIN_F〜MAX_F に収める）
MIN_F, MAX_F = 0.7, 1.5

_exemplar_vecs: dict[str, dict[str, list]] = {}       # モデル名 → 性格 → 見本の単位ベクトル
_lock: asyncio.Lock | None = None


def _unit(v) -> list[float]:
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


async def prepare(model: str, embed_fn=None) -> bool:
    """見本の文の埋め込みを作ってメモリに置く（モデルごとに 1 回）。作れなければ False（重みなしで続く）。"""
    global _lock
    if model in _exemplar_vecs:
        return True
    _lock = _lock or asyncio.Lock()
    async with _lock:
        if model in _exemplar_vecs:
            return True
        try:
            if embed_fn is None:
                from app.knowledge import context
                embed_fn = context.query_vector
            out: dict[str, list] = {}
            for intent, texts in EXEMPLARS.items():
                vecs = []
                for t in texts:
                    v, m = await embed_fn(t)
                    if v is None or (m and model and m != model):
                        return False
                    vecs.append(_unit(v))
                out[intent] = vecs
            _exemplar_vecs[model] = out
            return True
        except Exception:  # noqa: BLE001 - 見本が作れなくても検索は重みなしで続く
            logger.info("問いの性格の見本の埋め込みを作れませんでした（重みなしで続けます）")
            return False


def prepare_in_background(model: str) -> None:
    t = asyncio.ensure_future(prepare(model))
    t.add_done_callback(lambda f: f.exception() if not f.cancelled() else None)


def intent_weights(vector, model: str, temperature: float | None = None, min_gap: float | None = None) -> dict[str, float] | None:
    """性格ごとの重み（合計 1）。見本が無い・問いの埋め込みが無い・決め手が弱いときは None（均等＝重みなし）。"""
    ex = _exemplar_vecs.get(model)
    if vector is None or not ex:
        return None
    q = _unit(vector)
    sims = {i: max(sum(a * b for a, b in zip(q, e)) for e in vs) for i, vs in ex.items()}
    t = TEMPERATURE if temperature is None else temperature
    top = max(sims.values())
    exps = {i: math.exp((s - top) / t) for i, s in sims.items()}
    z = sum(exps.values())
    w = {i: x / z for i, x in exps.items()}
    ranked = sorted(w.values(), reverse=True)
    if ranked[0] - ranked[1] < (MIN_GAP if min_gap is None else min_gap):
        return None
    return w


def kind_factors(weights: dict[str, float] | None, strength: float | None = None) -> dict[str, float]:
    """性格の重み → 資料の種類ごとの係数。None（均等）は空＝全部 1.0。対応表に無い種類は 1.0。"""
    if not weights:
        return {}
    s = STRENGTH if strength is None else strength
    n = len(INTENTS)
    out: dict[str, float] = {}
    for intent, kinds in INTENT_KINDS.items():
        for k in kinds:
            a = sum(weights.get(i, 0.0) for i, ks in INTENT_KINDS.items() if k in ks)
            out[k] = min(MAX_F, max(MIN_F, 1.0 + s * (a * n - 1.0)))
    return out
