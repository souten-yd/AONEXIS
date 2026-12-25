"""Deep Research の量の表。深さ 2 段（しっかり・とことん）× 結果の形 3 つ（自動・表・つながりの図）で決める（設計: docs/design-research-renewal.md §2）。

ここに無い数を、設定や流れのコードに持たせない（前は設定 22 個と倍率の表に分かれ、どれが効いているか分からなかった）。
数を変えるときはここだけを直し、`python -m app.workflows.research_budget --write` で画面の生成物を作り直す。
古い指定の読み替えは research_levels が受け持つ。呼び出し側が明示した数（max_rounds・max_search_calls）は、表より優先する（with_numbers）。
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from app.workflows import research_levels as levels

MAX_CALLS = 72       # 明示できる検索の回数の上限
OLD_TOTAL_S = 600    # 数を明示して表より増やしたときの、全体の時間の上限


@dataclass(frozen=True)
class Budget:
    level: str
    shape: str = "auto"
    rounds: int = 2            # 集める周の数
    calls: int = 28            # 検索の回数
    sources: int = 0           # 報告に渡す資料の数（0 = モデルの窓から決める）
    pool: int = 120            # 集める候補の上限
    queries: int = 6           # 1 周の検索語の数（1 語 = 1 観点）
    results: int = 8           # 1 つの検索語で受け取る件数
    fetch: int = 8             # 1 周に本文を読むページの数
    papers: int = 3            # 1 周に本文（open access）を取りに行く論文の数
    full_chars: int = 6_000    # 1 件の資料から渡す字数の上限
    until: str = "covered"     # いつ集め終えるか: covered=観点に根拠がそろったら・primary=一次資料でそろったら・exhausted=新しい資料が出なくなったら
    fresh_min: float = 0       # exhausted のとき、1 周の結果のうち新しい資料の割合がこれ以下なら終える
    overview: bool = True      # 観点ごとの一覧で書く（research_broad）。False は 6 章の書き方（手元だけの調べ）
    verify_s: float = 0        # 照合の時間の上限（設定 verify_minutes の方が短ければ、短い方。0 = 設定だけ）
    verify_key_only: bool = True   # 数値・比較・結論の文だけを照合する（ほかは「未照合」と数える）
    followup: bool = False     # 根拠の無い主張のために探し直す
    entities: int = 0          # 表に並べる対象の数の上限（0 = 表を作らない）
    concepts: int = 0          # 図に出す言葉の数の上限（0 = 図を作らない）
    limit_s: float = 0         # 全体の時間の上限（0 = 無し）
    shape_s: float = 0         # そのうち、最後に表・図のために空けておく時間


# しっかり: 目安は Mac の手元のモデルで 150 秒（上限は、遅い回の打ち切り）。とことん: 上限の 10 分に、論文と公式の本文・探し直しまで入れる
_STANDARD = Budget("standard", rounds=2, calls=28, sources=55, pool=240, queries=8, results=10, fetch=32, papers=0, full_chars=900,
                   until="exhausted", fresh_min=0.2, verify_s=90, limit_s=300)
_THOROUGH = replace(_STANDARD, level="thorough", rounds=3, calls=48, papers=6, full_chars=2_500, until="primary",
                    verify_s=180, followup=True, limit_s=600)
_TABLE = [      # 表・図は、集めた資料の文から組むだけ（検索しない）。本流の量は「自動」と同じで、組んで照合する時間を最後に足す
    _STANDARD,
    replace(_STANDARD, shape="table", entities=8, limit_s=420, shape_s=120),
    replace(_STANDARD, shape="graph", concepts=12, limit_s=360, shape_s=60),
    _THOROUGH,
    replace(_THOROUGH, shape="table", rounds=2, calls=36, entities=10, verify_s=120, shape_s=150),
    replace(_THOROUGH, shape="graph", concepts=18, shape_s=90),
]
TABLE: dict[tuple[str, str], Budget] = {(b.level, b.shape): b for b in _TABLE}

# 外へ調べに行けない調べ（手元のコード・守る資料・秘密の会話）。資料は少なく長いので、1 件から多めに読む。時間は設定 verify_minutes だけで区切る
_LOCAL = replace(_STANDARD, sources=40, fetch=0, full_chars=2_000, verify_s=0, limit_s=0)
LOCAL: dict[str, Budget] = {"standard": _LOCAL, "thorough": replace(_LOCAL, level="thorough", rounds=3, calls=48, full_chars=4_000)}


def choose(level: str, shape: str = "auto", *, local: bool = False) -> Budget:
    """深さと形から量を決める。local は、公開の情報源を 1 つも使わない（使えない）調べ。"""
    full = TABLE[level, shape]
    return replace(LOCAL[level], shape=shape, entities=full.entities, concepts=full.concepts) if local else full


def with_numbers(b: Budget, *, rounds: int = 0, calls: int = 0) -> Budget:
    """呼び出し側が明示した数（0 は指定なし）を、表より優先する。表より増やしたときは、時間で切られて効かないことの無いよう、上限も広げる。"""
    more = rounds > b.rounds or calls > b.calls
    return replace(b, rounds=rounds or b.rounds, calls=calls or b.calls, limit_s=max(b.limit_s, OLD_TOTAL_S) if more and b.limit_s else b.limit_s)


def suggest(shape: str, plan_shape: str, intent_shape: str) -> str:
    """形が自動のときに勧める形（無ければ空）。勧めるだけで、表・図の段を足すかは利用者が選ぶ。"""
    if shape != "auto":
        return ""
    return "table" if plan_shape == "compare" else "graph" if intent_shape == "dig" else ""


def record(b: Budget, suggested: str = "") -> dict:
    """報告の記録（research.budget）に残す、使った深さ・形と量。"""
    return {"level": b.level, "shape": b.shape, "suggested": suggested, "local": not b.overview,
            "after": {"rounds": b.rounds, "calls": b.calls, "sources": b.sources, "verify_s": b.verify_s, "limit_s": b.limit_s}}


# ---- 画面の選択の文（名前, 時間の目安と向く問い, その英語）。時間は実測で書く（docs/design-research-shape.md §8） ----

LEVEL_TEXT = {
    "quick": ("さっと", "25〜45 秒で答え始める。事実の確認・最近の出来事に", "Starts answering in 25–45 s. For facts and recent events"),
    "standard": ("しっかり", "約 3〜5 分の報告。見渡し・候補探し・たいていの問いに", "A report in about 3–5 min. For overviews and most questions"),
    "thorough": ("とことん", "最長 10 分の報告。論文や公式の本文まで読む。数値の確かめ・原理に", "A report in up to 10 min. Reads papers and official documents. For checking figures and principles"),
}
SHAPE_TEXT = {
    "auto": ("自動", "観点ごとの一覧。表や図が向く問いなら、報告で勧めます", "A list by topic. Suggests a table or graph when one would help"),
    "table": ("表", "製品・方式・制度を同じ項目で並べる（最長 10 分）", "Compares products, methods or rules side by side (up to 10 min)"),
    "graph": ("つながりの図", "原理・仕組みを、鍵の概念のつながりでたどる（最長 7〜10 分）", "Follows how the key concepts depend on each other (up to 7–10 min)"),
}


def detail(b: Budget) -> str:
    """量の 1 行（エキスパートの表示）。"""
    parts = [f"集める周 {b.rounds}", f"検索 {b.calls} 回まで", f"資料 {b.sources} 件まで", f"照合 {b.verify_s:g} 秒まで"]
    parts += [f"対象 {b.entities} 件まで"] if b.entities else []
    parts += [f"図の言葉 {b.concepts} 個まで"] if b.concepts else []
    return "・".join([*parts, f"全体で最長 {b.limit_s / 60:g} 分"])


TS_PATH = "frontend/src/api/researchStyles.generated.ts"


def render_ts() -> str:
    """画面が読む生成物（TS_PATH）の中身。変えたら `python -m app.workflows.research_budget --write` で作り直す（試験が一致を確かめる）。"""
    import json

    def ts(value: object) -> str:
        return json.dumps(value, ensure_ascii=False)

    def rows(texts: dict[str, tuple[str, str, str]]) -> str:
        return "\n".join(f"  {{ id: {ts(i)}, label: {ts(name)}, note: {ts(note)}, noteEn: {ts(note_en)} }},"
                         for i, (name, note, note_en) in texts.items())

    amounts = "\n".join(f"  {ts(f'{b.level}/{b.shape}')}: {ts(detail(b))}," for b in _TABLE)
    old = {name: dict(zip(("level", "shape"), choice)) for name, choice in levels.OLD_STYLE.items()}
    return ("// 生成物: backend/app/workflows/research_budget.py・research_levels.py の表から作る。手で直さない（python -m app.workflows.research_budget --write）。\n"
            f"export const RESEARCH_LEVELS = [\n{rows(LEVEL_TEXT)}\n] as const;\n"
            f"export const RESEARCH_SHAPES = [\n{rows(SHAPE_TEXT)}\n] as const;\n"
            f"/** 深さ/形ごとの量（エキスパートの表示）。 */\nexport const RESEARCH_AMOUNTS: Record<string, string> = {{\n{amounts}\n}};\n"
            "/** 前の版の選択の読み替え（ブラウザに残った選択・保存した会話）。 */\n"
            f"export const OLD_STYLE = {ts(old)} as const;\n"
            f"export const OLD_DEPTH = {ts(levels.OLD_DEPTH)} as const;\n"
            f"export const MODE_LEVEL = {ts(levels.MODE_LEVEL)} as const;\n")


if __name__ == "__main__":      # python -m app.workflows.research_budget --write | --check
    import sys
    from pathlib import Path

    path = Path(__file__).resolve().parents[3] / TS_PATH
    if "--write" in sys.argv:
        path.write_text(render_ts(), encoding="utf-8")
    elif "--check" in sys.argv:
        sys.exit(0 if path.exists() and path.read_text(encoding="utf-8") == render_ts() else 1)
