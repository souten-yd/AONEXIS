"""「分からない事と次に掘る所」の章（設計: docs/design-research-renewal.md §2.2 の 7）。

書かせるのは LLM だが、章に載せるかは決まりで見る: 一覧に無い数値や名前を持つ項目と、観点の名前を言い換えただけの項目は載せない。
1 つも残らなければ、一覧から決まりで言えること（資料どうしで違う数値・項目の少ない観点）を書く。「資料に無い」とは言わない（見たのは一覧だけ）。
"""
from __future__ import annotations

import re

from app.workflows import research_judge as rj
from app.workflows.research_sentences import points_of, tidy, unmarked

NEXT_TITLE = "分からない事と次に掘る所"
UNKNOWN_HEAD = "### 分からない事"
NEXT_HEAD = "### 次に掘る所"
LIST_ONLY = "> この一覧から見た不足です。資料の全文は確かめていません。"
THIN = 2                # 項目がこれ以下の観点は、書けていることが少ないと知らせる
MAX_ITEMS = 5

ASK = (
    "上の一覧を読み、次の 2 つを、この見出しのまま書いてください。\n"
    f"{UNKNOWN_HEAD}\n「- 」で始まる項目を 3 つまで。問いの人が一覧を使おうとして困る所を、1 項目 1 文・70 字以内で具体的に書く。次のどれかにする。言い方が違うだけで食い違っていない所は書かない。\n"
    "・資料どうしで数値や言い分が違う所: 何が、どの値とどの値で違うか。違いの元になりそうな条件（時点・大きさ・対象・含む物）のうち、一覧に書いていない物はどれか。\n"
    "・数値や話はあるのに、いつの・どの条件の・誰が調べた物かが一覧に無く、そのままでは使えない所。\n"
    "・問いに答えるのに要るのに、一覧に 1 行も無い具体的な事。\n"
    "一覧の行を使った項目には、その行の[番号]を文の終わりに付ける。「〇〇の詳細が分からない」のように、観点の名前を言い換えただけの項目は書かない。"
    "あなたが見ているのは資料の全文ではなく一覧だけなので、「資料に無い」と書かず「この一覧では分からない」と書く。\n"
    f"{NEXT_HEAD}\n「- 」で始まる項目を 3 つまで。上の分からない事を片づける調べ物を、次の調査の依頼としてそのまま使える 1 文・40 字以内で書く。"
    "調べる物の名前・時期・条件・比べる相手を入れる（「〇〇の詳細を調べる」とは書かない。「問い」「理由」などの語や説明、番号は付けない）。"
)

Row = tuple[str, list[int]]      # (文, 出典の番号)

_ITEM = re.compile(r"\s*(?:[-*・•]|\d+[.)．]\s)\s*(\S.*)")
_FILLER = re.compile(r"この一覧(?:だけ)?(?:で|から)は|(?:明らか|明確|不明)(?:で(?:は)?|に)?|分か(?:ら|り)\w*|について|に関する|詳細|詳し[いく]|具体的\w?|全容|全体像|情報|内容|状況|方法"
                     r"|(?:調査|確認|整理|把握|調べ)\w*|してください|する|した|ない|です|ます|[のをがはにでともやな]")


def listed(query: str, rows_text: str) -> str:
    """結論とこの章の依頼文の、同じ書き出し（長い一覧を先に置く。続けて聞くと、サーバーが読み終えた分を使い回せる）。"""
    return f"調査の問い: {query}\n\n観点ごとの一覧:\n{rows_text}"


def ask(rows_text: str, query: str, gaps: list[str], differ: list[list[Row]], thin: list[tuple[str, int]]) -> str:
    """章を書かせる依頼文。gaps は集めるときに足りなかった観点、differ は数値の食い違いそうな行の組、thin は項目の少ない観点と行の数。"""
    hints = ["資料どうしで違うかもしれない行:\n" + "\n".join("- " + " ／ ".join(t + "".join(f"[{n}]" for n in nums[:2]) for t, nums in group) for group in differ)] if differ else []
    if few := [f"- {title}（{count} 行）" for title, count in thin]:
        hints.append("行の少ない観点:\n" + "\n".join(few))
    if gaps:
        hints.append("集めるときに足りなかったもの:\n" + "\n".join(f"- {g}" for g in gaps))
    return "\n\n".join([listed(query, rows_text), *hints, ASK])


def usable(text: str) -> bool:
    return any(map(_ITEM.match, text.splitlines()))


def _bare(line: str, titles: list[str]) -> bool:
    """観点の名前と決まり文句を除くと、ほとんど何も残らない項目か。"""
    for title in sorted(titles, key=len, reverse=True):
        line = line.replace(title, "")
    return len(re.findall(r"[^\W_]", _FILLER.sub("", line))) < 6


def _items(text: str) -> list[str]:
    """「- 」で始まる項目。終わりに付けた [観点の名前] は、どの資料も指さないので除く。"""
    return list(dict.fromkeys(re.sub(r"\s*\[[^\[\]\d]+\](?=[。.]?$)", "", m.group(1).strip()) for line in text.splitlines() if (m := _ITEM.match(line))))


def _spoken(item: str) -> str:
    """印を除いた文。「[17]と[45]で違う」のように番号を名前として使った所だけは、「資料 17 と資料 45 で違う」と読める形で残す。"""
    return unmarked(re.sub(r"(^|[と、。／])((?:\[\d+(?:\.\d+)?\]\s*)+)(?=[のとではがにをもや])",
                           lambda m: f"{m.group(1)}資料 {'・'.join(dict.fromkeys(str(n) for n, _ in points_of(m.group(2))))} ", item))


def _checked(item: str, rows: list[Row], known: str) -> str:
    """一覧にある数値と名前だけで書いた項目なら、資料の番号を添えた 1 行。違えば空。番号は [12] の形にしない（照合した主張と読み違えないように）。"""
    body, cited = unmarked(item), list(dict.fromkeys(n for n, _ in points_of(item)))
    named = [(text, nums) for text, nums in rows if set(nums) & set(cited)]
    if rj.unseen_figures(body, " ".join([known, *(t for t, _ in rows)])) or rj.unknown_names(body, " ".join([known, *(t for t, _ in rows)])):
        return ""
    if rj.unseen_figures(body, " ".join([known, *(t for t, _ in named)])):      # 番号の付け違い
        cited = []
    said = _spoken(item)
    cited = [n for n in cited if any(n in nums for _, nums in named) and not re.search(rf"資料 (?:\d+・)*{n}(?!\d)", said)]
    return said + (f"（資料 {'・'.join(map(str, cited[:6]))}）" if cited else "")


def _by_rule(differ: list[list[Row]], thin: list[tuple[str, int]]) -> list[str]:
    out = ["資料によって書いてあることが違います: " + "／".join(f"「{t.rstrip('。')}」（資料 {'・'.join(map(str, nums[:2]))}）" for t, nums in group[:3]) for group in differ[:2]]
    return out + [f"「{title}」は、確かめられた項目が {count} 件だけです。" for title, count in thin[:2]]


def chapter(text: str, *, query: str, titles: list[str], rows: list[Row], differ: list[list[Row]], thin: list[tuple[str, int]], lost: str = "") -> str:
    """返事を章にする。「無い」と言えるだけの物を見ていないことは、モデルの書き方に任せず必ず出す。"""
    head, found, rest = tidy(text).partition(NEXT_HEAD)
    unknown = [line for item in _items(head) if not _bare(unmarked(item), titles) and (line := _checked(item, rows, query))]
    plain = "\n".join(f"- {line.strip()}" for line in rest.splitlines() if line.strip() and not re.match(r"\s*[#>]", line))      # 「- 」を付けずに 1 行ずつ書いた返事
    asks = [_spoken(item) for item in _items(rest) or _items(plain)]
    asks = [a for a in asks if not _bare(a, titles)] or asks
    parts = [f"## {NEXT_TITLE}", f"{UNKNOWN_HEAD}", LIST_ONLY + (f"\n{lost}" if lost else ""),
             "\n".join(f"- {x}" for x in (unknown or _by_rule(differ, thin))[:MAX_ITEMS])]
    if found and asks:
        parts += [NEXT_HEAD, "\n".join(f"- {x}" for x in asks[:MAX_ITEMS])]
    return "\n\n".join(p for p in parts if p)


def next_questions(report: str) -> list[str]:
    """「次に掘る所」に書かれた問い（画面の「掘る」のボタンに使う）。"""
    part = report.partition(NEXT_HEAD)[2]
    part = re.split(r"(?m)^#{1,3} ", part)[0]
    rows = [re.sub(r"\[[0-9A-Z]{1,4}\]|\*\*|^問い\s*\d*\s*[:：]\s*", "", line[2:].strip()) for line in part.splitlines() if line.startswith("- ")]
    found = [re.split(r"[:：]\s*(?=理由|[^/\d])|——|（理由", row)[0].strip(" 「」。") for row in rows]
    return [q[:200] for q in found if len(q) >= 6][:5]
