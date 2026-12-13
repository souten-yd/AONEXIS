"""資料の種類の語彙（2026-12-13）。**id・表示名・並び・どこから引くかを、ここ 1 か所だけが持つ**。

利用者「探すの項目がめっちゃ増えてきてる。技術と知識とかほぼ同じことを言ってると思う。被っているものがあったら統一して」。
探す（串刺し検索の type・画面のチップ）・資料（一覧の分類）・入れる（種類の名前）・AI の重み（search_weights.material_kind・INTENT_KINDS）は、
すべてこの表を読む。画面（frontend）は `GET /api/v1/knowledge/material-kinds` でこの表を受け取り、読み替えの表を自前で持たない。

- 手元（local）: 文書の category（library.CATEGORIES が読む）。patent・standard・paper・book・general・research。
- Noesis（noesis）: 手元に文書が無く、Noesis の技術・ソフトウェアの分野にある。**ident の接頭辞で 1 つの種類に決まる**（lecture＝ocw:・benchmark＝simbench:・code_ref＝simref:）。
  それ以外の Noesis の文書は general。1 つの文書は 1 つの種類にだけ出る（講座が「一般」と「技術」の両方に出ていた不具合の直し）。
- ニュースは資料ではなく別の入口（news・thing・event）。ここでは NEWS_TYPES として持つ。
- 参照コード（code_ref）は知識の要点の型「実装」（essence.ESSENCE_KINDS の implementation）と名前が重ならないように「参照コード」と呼ぶ。
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Kind:
    id: str
    label: str
    source: str               # local（手元の文書の category）/ noesis（手元に文書が無い。ident の接頭辞で見分ける）
    ident_prefix: str = ""    # noesis の種類の見分け方（Noesis の文書の ident の始まり）
    shards: tuple[str, ...] = ()   # noesis の種類の置き場（Noesis の分野）


# 並びは画面のチップの並び（特許・規格・論文・本・講座・参照コード・ベンチマーク・一般・調査）
MATERIALS: tuple[Kind, ...] = (
    Kind("patent", "特許", "local"),
    Kind("standard", "規格", "local"),
    Kind("paper", "論文", "local"),
    Kind("book", "本", "local"),
    Kind("lecture", "講座", "noesis", "ocw:", ("engineering",)),
    Kind("code_ref", "参照コード", "noesis", "simref:", ("software",)),
    Kind("benchmark", "ベンチマーク", "noesis", "simbench:", ("software",)),
    Kind("general", "一般", "local"),
    Kind("research", "調査", "local"),
)
NEWS_TYPES = ("news", "thing", "event")          # ニュース（記事・Noesis の物・出来事）。資料ではない
NEWS_LABEL = "ニュース"

IDS = tuple(k.id for k in MATERIALS)
LABEL = {k.id: k.label for k in MATERIALS}
LOCAL_IDS = tuple(k.id for k in MATERIALS if k.source == "local")          # 手元の文書の category（library.CATEGORIES）
NOESIS_IDS = tuple(k.id for k in MATERIALS if k.source == "noesis")        # 講座・参照コード・ベンチマーク
IDENT_KIND = tuple((k.ident_prefix, k.id) for k in MATERIALS if k.ident_prefix)
SEARCH_TYPES = ("news",) + IDS + ("thing", "event")                         # 串刺し検索の type（unified_search.TYPES）
LOCAL_SEARCH_TYPES = ("news",) + LOCAL_IDS                                 # 手元で引ける type

# 古い呼び方の読み替え（API・URL の互換）。tech は講座・参照コード・ベンチマークの全部
ALIAS = {"tech": NOESIS_IDS, "code_ref": ("code_ref",), "implementation": ("code_ref",)}


def kind_of_ident(ident: str) -> str:
    """Noesis の文書の ident から資料の種類（講座・参照コード・ベンチマーク）。当たらなければ空。"""
    ident = str(ident or "")
    for prefix, kind in IDENT_KIND:
        if ident.startswith(prefix):
            return kind
    return ""


def expand(values) -> tuple[str, ...]:
    """種類の指定（カンマ区切りの文字・配列）を id の並びへ。tech は 3 つへ広げる。未知の語は返さずに落とす（呼ぶ側が検査する）。"""
    items = values.split(",") if isinstance(values, str) else list(values or [])
    out: list[str] = []
    for item in (i.strip() for i in items):
        out += ALIAS.get(item, (item,)) if item else ()
    return tuple(dict.fromkeys(out))


def table() -> dict:
    """画面へ渡す表（GET /api/v1/knowledge/material-kinds）。"""
    return {"materials": [{"id": k.id, "label": k.label, "source": k.source} for k in MATERIALS],
            "news": {"types": list(NEWS_TYPES), "label": NEWS_LABEL},
            "scopes": [{"id": "all", "label": "すべて"}, {"id": "materials", "label": "資料"}, {"id": "news", "label": NEWS_LABEL}]}
