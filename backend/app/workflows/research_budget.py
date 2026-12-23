"""Deep Research「調べ方」ごとの予算の配り直し（設計: docs/design-research-shape.md §4）。

調べ方は「広さ・深さ・確かさ」への配分。比べる・掘る・一次資料を掘るは、ふつうの調査に段を上乗せせず、その分だけふつうの周回
（探索の周回数・検索の回数・検証の時間・出典の数）を減らして配り直す。#1124 の試しでは、ふつうの調査 約 17 分の後に表の段が足されて約 22 分かかっていた。

表の値は、ふつうの調査（survey）を 1.0 とした倍率。範囲の外へは出さない。「広く浅く」は倍率でなく、進め方の数（Flow）を直に決める
（2026-12-23: 倍率 1.25 では、標準より多く集めて同じ書き方・同じ照合をするだけで、時間が延びて引用は増えなかった）。広さ・深さ・確かさの列は設計の表をそのまま持ち、画面と報告に出す。
"""
from __future__ import annotations

from dataclasses import dataclass

STYLES = ("broad", "survey", "compare", "dig", "primary")
LABEL = {"broad": "広く浅く", "survey": "標準", "compare": "比べる", "dig": "根っこまで掘る", "primary": "一次資料を掘る"}
# 画面の「調べ方」の選択に出す 1 行（向く問い）と、結果の形。画面は生成物 frontend/src/api/researchStyles.generated.ts を読む（自前の表を持たない）
FITS = {"broad": "見渡し・候補探し", "survey": "たいていの問い", "compare": "製品・方式・制度を同じ項目で並べる", "dig": "原理・仕組みを下の層までたどる", "primary": "確かめ・数値の出典"}
# 選ぶ前に知っておくこと（時間の目安・浅くなる所）の（日本語, 英語）。時間は実測で書く（docs/design-research-shape.md §8）
NOTE = {"broad": ("目安 5〜8 分（最長 10 分）。広く見渡す代わりに 1 件ごとの読み込みは浅く、資料と照らして確かめるのは数値・比較・結論だけです",
                  "About 5–8 min (10 at most). Covers many sources but reads each one lightly; only numbers, comparisons and conclusions are checked against them.")}
RESULT = {"broad": "観点の一覧", "survey": "", "compare": "表", "dig": "つながりの図", "primary": "つながりの図"}
MIN_ROUNDS, MAX_ROUNDS = 2, 6
MIN_CALLS, MAX_CALLS = 8, 72
MIN_SOURCES, MAX_SOURCES = 12, 48


@dataclass(frozen=True)
class Flow:
    """進め方の数。既定は標準の値で、違う調べ方だけが TABLE で上書きする（調べ方の名前で分岐を散らさない）。0 は「深さの指定と倍率で決める」。"""
    rounds: int = 0            # 探索の周回数
    calls: int = 0             # 検索の回数
    sources: int = 0           # 報告に渡す資料の数
    verify_s: float = 0        # 照合の時間の上限（利用者の設定がこれより短ければ、短い方）
    pool: int = 120            # 集める候補の上限
    queries: int = 6           # 1 周の検索語の数（1 語 = 1 観点）
    results: int = 8           # 1 つの検索語で受け取る件数
    fetch: int = 0             # 1 周に本文を読むページの数（0 = 標準）
    full_chars: int = 6_000    # 1 件の資料から渡す字数の上限
    fresh_min: float = 0       # 1 周の結果のうち新しい資料の割合がこれを下回ったら、集めるのをやめる
    overview: bool = False     # 観点ごとの一覧で報告を書く（research_broad。編集・全体の書き直しをしない）
    verify_key_only: bool = False   # 数値・比較・結論の文だけを照合する（ほかは「未照合」と数える）
    followup: bool = True      # 根拠の無い主張のための追加の検索と再照合
    limit_s: float = 0         # 調査の全体の時間の上限（0 = 無し）


@dataclass(frozen=True)
class Budget:
    rounds: float          # 探索の周回数の倍率
    calls: float           # 検索の回数の倍率
    verify: float          # 検証の時間の倍率
    sources: float         # 出典の数の倍率
    depth: int             # 掘る段の深さ（0 は掘らない。dig では設定 dr_dig_depth が優先）
    oa_extra: int = 0      # 論文の本文（OA）を取る件数の上乗せ
    until: str = "covered"  # 集めるのをいつやめるか: covered=サブ質問に根拠がそろったら・primary=一次資料でそろったら・exhausted=新しい資料が出なくなったら
    concept_cap: int = 0   # 概念の数の上限を絞る（0 は設定のまま）
    breadth: str = ""      # 設計の表（画面・報告用）
    deep: str = ""
    sure: str = ""
    flow: Flow = Flow()


# 渡す資料の数（sources）などを変えるときは、ここだけを直して `python -m app.workflows.research_budget --write` を流す
_BROAD = Flow(rounds=2, calls=28, sources=55, verify_s=90, pool=240, queries=8, results=10, fetch=32, full_chars=1_500, fresh_min=0.2,
              overview=True, verify_key_only=True, followup=False, limit_s=600)
TABLE: dict[str, Budget] = {
    "broad": Budget(1.0, 1.0, 1.0, 1.0, 0, until="exhausted", breadth=f"飽和まで（候補 {_BROAD.pool}・資料 {_BROAD.sources}）", deep="0 段（1 件の読み込みは浅い）", sure="二次資料も可・照合は数値と比較と結論だけ",
                    flow=_BROAD),
    "survey": Budget(1.0, 1.0, 1.0, 1.0, 0, breadth="中", deep="0 段（鍵の概念の掘りは勧めるだけ）", sure="原典を優先"),
    "compare": Budget(0.5, 0.6, 0.6, 0.8, 0, breadth="飽和まで＋枠をそろえる", deep="0 段", sure="原典を優先（仕様・法令）"),
    "dig": Budget(0.5, 0.6, 0.6, 0.8, 1, breadth="小", deep="1〜2 段", sure="原典・教科書"),
    "primary": Budget(0.75, 0.8, 1.2, 0.8, 1, oa_extra=3, until="primary", concept_cap=2, breadth="小", deep="1 段", sure="原典の本文に届くまで"),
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
    verify_new = None if verify_s is None else min(verify_s * b.verify, b.flow.verify_s or float("inf"))
    return {"rounds": b.flow.rounds or clamp(round(rounds * b.rounds), MIN_ROUNDS, MAX_ROUNDS),
            "calls": b.flow.calls or clamp(round(calls * b.calls), MIN_CALLS, MAX_CALLS),
            "sources": b.flow.sources or clamp(round(sources * b.sources), MIN_SOURCES, MAX_SOURCES), "verify_s": verify_new, "changed": True}


def flow(style: str) -> Flow:
    return TABLE.get(style, TABLE["survey"]).flow


def record(style: str, reason: str, before: dict, after: dict) -> dict:
    b = TABLE.get(style, TABLE["survey"])
    return {"style": style, "label": LABEL.get(style, style), "reason": reason, "breadth": b.breadth, "depth": b.deep, "sure": b.sure,
            "before": before, "after": {k: v for k, v in after.items() if k != "changed"}}


TS_PATH = "frontend/src/api/researchStyles.generated.ts"


def render_ts() -> str:
    """frontend/src/api/researchStyles.generated.ts の中身。変えたら `python -m app.workflows.research_budget --write` で作り直す（試験が一致を確かめる）。"""
    rows = ",\n".join(f'  {{ id: "{s}", label: "{LABEL[s]}", fits: "{FITS[s]}", result: "{RESULT[s]}", note: "{NOTE.get(s, ("", ""))[0]}", noteEn: "{NOTE.get(s, ("", ""))[1]}", breadth: "{TABLE[s].breadth}", depth: "{TABLE[s].deep}", sure: "{TABLE[s].sure}" }}'
                      for s in STYLES)
    return ("// 生成物: backend/app/workflows/research_budget.py の表から作る。手で直さない（python -m app.workflows.research_budget --write）。\n"
            f"export const RESEARCH_STYLES = [\n{rows},\n] as const;\n")


if __name__ == "__main__":      # python -m app.workflows.research_budget --write | --check
    import sys
    from pathlib import Path

    path = Path(__file__).resolve().parents[3] / TS_PATH
    if "--write" in sys.argv:
        path.write_text(render_ts(), encoding="utf-8")
    elif "--check" in sys.argv:
        sys.exit(0 if path.exists() and path.read_text(encoding="utf-8") == render_ts() else 1)
