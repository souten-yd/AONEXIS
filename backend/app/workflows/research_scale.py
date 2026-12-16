"""Deep Research 段 5「規模」: 問いの種類で調べる量（ラウンド数・検索の回数・読む資料の数・出典の数）を変える
（設定 dr_scale・既定 切。docs/PLAN-deepresearch-product-level.md）。

種類の判定は段 3 の語の規則（research_writing.classify_question）を使い、LLM を呼ばない（再発明しない）。
「簡単な問い」は概説で短く（24 字以内・URL なし・比較や数値の語なし）。
根拠の表:
- Anthropic の multi-agent research: 単純な事実の確認は 1 agent・3〜10 回の呼び出し、比較は 2〜4 agent・各 10〜15 回、複雑な調査は 10 agent 超。
  → 簡単な問いは小さく（時間を減らす）、比較・一覧・論争は標準以上。
- 数値の多い技術・比較・論争は、検索や出典を増やさず、読む深さ（メモ抽出の塊の長さ）を増やす（検索・引用を増やすと事実の一致が下がる）。
- 一覧は漏れが主な失点なので出典だけ増やす。止め条件は coverage の自己採点でなく「新しいメモが 2 周なし」（deep_research）。
- 利用者が最大ラウンド・最大検索数を明示したとき、深さの指定が優先で、この表は掛けない（呼び出し側が scale を渡さない）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from app.workflows import research_writing

# 種類: (ラウンドの増減, 検索回数の倍率, 1 ラウンドに本文を読む資料数, 出典数の倍率, 読む深さの倍率)
# 方向（2026-12-06 の調査）: 検索・引用を増やすと事実の一致（C.Acc）が下がる。規模の表は「検索を増やす」でなく
# 「読む深さを増やす（深さの倍率＝メモ抽出で 1 資料に見せる塊の長さ）・簡単な問いは時間を減らす」へ。ラウンドの増減と検索の倍率は 0 以下、出典の倍率は一覧だけ 1 超。
SCALE_TABLE: dict[str, tuple[int, float, int, float, float]] = {
    "simple": (-1, 0.5, 5, 0.7, 1.0),
    "overview": (0, 0.75, 6, 0.85, 1.0),
    "compare": (0, 1.0, 8, 1.0, 1.5),
    "list": (0, 1.0, 8, 1.25, 1.0),
    "numeric": (0, 1.0, 8, 1.0, 2.0),
    "controversy": (0, 1.0, 8, 1.0, 1.5),
}
MIN_ROUNDS, MAX_ROUNDS = 2, 6
DEEP_CALLS = 48  # 下見1回 + 4周 ×（Web6回 + 学術3回）+ 検証11回
MIN_CALLS, MAX_CALLS = 8, 72
MIN_SOURCES, MAX_SOURCES = 12, 48
DEFAULT_FETCH = 8
SIMPLE_MAX_CHARS = 24


@dataclass
class Scale:
    kind: str            # simple・overview・compare・list・numeric・controversy
    rounds: int
    search_calls: int
    fetch_per_round: int
    max_sources: int
    read_depth: float = 1.0   # メモ抽出で 1 資料に見せる塊の長さの倍率

    def as_dict(self) -> dict:
        return {"kind": self.kind, "rounds": self.rounds, "search_calls": self.search_calls,
                "fetch_per_round": self.fetch_per_round, "max_sources": self.max_sources, "read_depth": self.read_depth}


def kind_of(query: str) -> str:
    kind = research_writing.classify_question(query)
    text = str(query or "").strip()
    if kind == "overview" and len(text) <= SIMPLE_MAX_CHARS and not re.search(r"https?://", text):
        return "simple"
    return kind


def decide(query: str, max_rounds: int, max_search_calls: int, max_sources: int) -> Scale:
    """基準（深さの指定から決まった値）に種類の表を掛ける。範囲の外へは出さない。"""
    kind = kind_of(query)
    d_rounds, calls_x, fetch, src_x, depth = SCALE_TABLE[kind]
    return Scale(
        kind=kind,
        rounds=max(MIN_ROUNDS, min(MAX_ROUNDS, max_rounds + d_rounds)),
        search_calls=max(MIN_CALLS, min(MAX_CALLS, round(max_search_calls * calls_x))),
        fetch_per_round=fetch,
        max_sources=max(MIN_SOURCES, min(MAX_SOURCES, round(max_sources * src_x))),
        read_depth=depth,
    )
