"""Deep Research「調べ方」ごとの予算の配り直し（設計: docs/design-research-shape.md §4）。

調べ方は「広さ・深さ・確かさ」への配分。比べる・掘る・一次資料を掘るは、ふつうの調査に段を上乗せせず、その分だけふつうの周回
（探索の周回数・検索の回数・検証の時間・出典の数）を減らして配り直す。#1124 の試しでは、ふつうの調査 約 17 分の後に表の段が足されて約 22 分かかっていた。

表の値は、ふつうの調査（survey）を 1.0 とした倍率。範囲の外へは出さない。広さ・深さ・確かさの列は設計の表をそのまま持ち、画面と報告に出す。
"""
from __future__ import annotations

from dataclasses import dataclass

STYLES = ("broad", "survey", "compare", "dig", "primary")
LABEL = {"broad": "広く浅く", "survey": "標準", "compare": "比べる", "dig": "根っこまで掘る", "primary": "一次資料を掘る"}
MIN_ROUNDS, MAX_ROUNDS = 2, 6
MIN_CALLS, MAX_CALLS = 8, 72
MIN_SOURCES, MAX_SOURCES = 12, 48


@dataclass(frozen=True)
class Budget:
    rounds: float          # 探索の周回数の倍率
    calls: float           # 検索の回数の倍率
    verify: float          # 検証の時間の倍率
    sources: float         # 出典の数の倍率
    depth: int             # 掘る段の深さ（0 は掘らない。dig では設定 dr_dig_depth が優先）
    oa_extra: int = 0      # 論文の本文（OA）を取る件数の上乗せ
    concept_cap: int = 0   # 概念の数の上限を絞る（0 は設定のまま）
    breadth: str = ""      # 設計の表（画面・報告用）
    deep: str = ""
    sure: str = ""


TABLE: dict[str, Budget] = {
    "broad": Budget(1.25, 1.25, 0.7, 1.25, 0, breadth="飽和まで（上限大）", deep="0 段", sure="二次資料も可"),
    "survey": Budget(1.0, 1.0, 1.0, 1.0, 0, breadth="中", deep="0 段（鍵の概念の掘りは勧めるだけ）", sure="原典を優先"),
    "compare": Budget(0.5, 0.6, 0.6, 0.8, 0, breadth="飽和まで＋枠をそろえる", deep="0 段", sure="原典を優先（仕様・法令）"),
    "dig": Budget(0.5, 0.6, 0.6, 0.8, 1, breadth="小", deep="1〜2 段", sure="原典・教科書"),
    "primary": Budget(0.75, 0.8, 1.2, 0.8, 1, oa_extra=3, concept_cap=2, breadth="小", deep="1 段", sure="原典の本文に届くまで"),
}


def decide(explicit: str, plan_shape: str, intent_shape: str, compare_auto: bool, dig_auto: bool) -> tuple[str, str]:
    """(使う調べ方, 理由)。利用者の明示が最優先。自動の判定は勧めるだけで、auto が入のときだけ段を動かす
    （理由: explicit・auto・suggested（比べるを勧める）・suggested_dig（掘るを勧める）・default）。"""
    if explicit in STYLES:
        return explicit, "explicit"
    if plan_shape == "compare":
        return ("compare", "auto") if compare_auto else ("survey", "suggested")
    if intent_shape == "dig":
        return ("dig", "auto") if dig_auto else ("survey", "suggested_dig")
    return "survey", "default"


def apply(style: str, rounds: int, calls: int, sources: int, verify_s: float | None) -> dict:
    """基準（深さの指定・規模から決まった値）に調べ方の倍率を掛ける。survey は変えない。"""
    b = TABLE.get(style, TABLE["survey"])
    if style == "survey":
        return {"rounds": rounds, "calls": calls, "sources": sources, "verify_s": verify_s, "changed": False}
    clamp = lambda v, lo, hi: max(lo, min(hi, v))      # noqa: E731
    return {"rounds": clamp(round(rounds * b.rounds), MIN_ROUNDS, MAX_ROUNDS), "calls": clamp(round(calls * b.calls), MIN_CALLS, MAX_CALLS),
            "sources": clamp(round(sources * b.sources), MIN_SOURCES, MAX_SOURCES),
            "verify_s": None if verify_s is None else verify_s * b.verify, "changed": True}


def record(style: str, reason: str, before: dict, after: dict) -> dict:
    b = TABLE.get(style, TABLE["survey"])
    return {"style": style, "label": LABEL.get(style, style), "reason": reason, "breadth": b.breadth, "depth": b.deep, "sure": b.sure,
            "before": before, "after": {k: v for k, v in after.items() if k != "changed"}}
