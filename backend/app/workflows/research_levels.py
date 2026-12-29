"""調査の「深さ」と「結果の形」。入口（会話・Workflow・MCP・ブラウザに残った選択）の古い指定を、ここの 1 か所だけで読み替える。

正は level（quick さっと・standard しっかり・thorough とことん）と shape（auto・table 表・graph つながりの図）の 2 つ。
前は「深さ 4 つ × 検索深度 4 つ × 調べ方 5 つ」の 27 通りで、「標準」が 3 つの意味で出ていた（設計: docs/design-research-renewal.md §2.1）。
古い指定は断らずに受ける: 調べ方 style・deep_style（broad・survey・compare・dig・primary）、検索深度 depth・deep_depth
（quick・standard・deep・exhaustive・custom）、会話の mode（web・research・academic・deep）。知らない値は、無い物として扱う。

量（周・検索の回数・資料の数・時間）は research_budget の表が持つ。画面の生成物（researchStyles.generated.ts）もこの表から作る。
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import NamedTuple

LEVELS = ("quick", "standard", "thorough")
SHAPES = ("auto", "table", "graph")
REPORT_LEVELS = LEVELS[1:]        # 報告を作る深さ。quick は会話の中で答えるだけで、形も選べない
DEFAULT = "standard"

# 古い名前 → 新しい選択
OLD_STYLE = {"broad": ("standard", "auto"), "survey": ("standard", "auto"), "compare": ("standard", "table"),
             "dig": ("thorough", "graph"), "primary": ("thorough", "auto")}
OLD_DEPTH = {"quick": "standard", "standard": "standard", "deep": "standard", "custom": "standard", "exhaustive": "thorough"}
MODE_LEVEL = {"web": "quick", "academic": "quick", "research": "standard", "deep": "standard"}

LEVEL_PATTERN, SHAPE_PATTERN = (f"^(|{'|'.join(names)})$" for names in (LEVELS, SHAPES))


class Choice(NamedTuple):
    level: str
    shape: str


def read(*, level: str = "", shape: str = "", style: str = "", depth: str = "") -> Choice:
    """深さと形を決める。新しい指定（level・shape）→ 古い調べ方（style）→ 古い検索深度（depth）→ 既定（しっかり・自動）の順。

    古い検索深度の quick は「2 周・8 検索の報告」のことで、新しい quick（会話の中で答える）ではない。"""
    from_style = OLD_STYLE.get(style)
    got = level if level in LEVELS else from_style[0] if from_style else OLD_DEPTH.get(depth, DEFAULT)
    form = shape if shape in SHAPES else from_style[1] if from_style else "auto"
    return Choice(got, "auto" if got == "quick" else form)


def read_report(*, level: str = "", **given: str) -> Choice:
    """報告を作る入口（Workflow の research.deep・MCP・会話の中の報告の道）。「さっと」には報告の道が無いので、しっかりで調べる。"""
    return read(level=level if level in REPORT_LEVELS else "", **given)


def legacy_primary(style: str, *, mode: str = "deep") -> bool:
    """「一次資料を優先」は古い報告の意図。深さ・図表や他モードに残った設定からは推定しない。"""
    return mode == "deep" and style == "primary"


def read_chat(mode: str, *, sources: Iterable[str] | None = None, **given: str) -> tuple[str, Choice]:
    """会話の調査の（通す道, 選択）。道は web・academic（会話の中で答える）か deep（報告を作る）。

    level の無い古い画面では mode が深さを表していた。古い調べ方・検索深度は mode=deep のときだけ効いていたので、ほかの mode では見ない
    （ブラウザに残った古い選択が、毎回送られてくる）。「論文だけ」は深さでなく、情報源の選択で決める。"""
    if given.get("level") in LEVELS or mode == "deep":
        choice = read(**given)
        papers = mode == "academic" or (mode != "web" and set(sources or ()) == {"academic"})      # mode=web は「Web で答える」の指定
    else:
        choice = read(level=MODE_LEVEL.get(mode, DEFAULT), shape=given.get("shape", ""))
        papers = mode == "academic"
    if choice.level in REPORT_LEVELS:
        return "deep", choice
    return ("academic" if papers else "web"), choice
