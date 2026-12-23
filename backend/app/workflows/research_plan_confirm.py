"""Deep Research 段 5「計画の確認」（設定 dr_plan_confirm・既定 切。docs/PLAN-deepresearch-product-level.md）。

切（既定）なら今までどおり確認なしで続ける。入のとき、1 回目の依頼は計画だけを作ってチャットに見せて止まり
（assistant のメッセージの meta.deep_plan に問い・計画を残す）、次の発言を次の 3 つに分ける。
- 続ける（「続けて」「OK」「この計画で」など）: 残した計画で調査を最後まで進める。
- やめる（「やめて」「キャンセル」）: 調べない。
- 直す（それ以外の文）: 発言を直しの指示として計画を LLM で直し、もう一度見せる。
判定は語の規則だけ（LLM を呼ばない）。直しは 1 回の LLM 呼び出し。
"""
from __future__ import annotations

import json
import re

GO = re.compile(r"^\s*(はい|ok|okay|go|yes|続け|進め|実行|お願い|この(計画|まま|内容)(で|を|に)|問題(ない|なし)|大丈夫|それで|いいよ|いい(です)?[。!！ ]*$|proceed|continue|looks good|lgtm)", re.I)
CANCEL = re.compile(r"^\s*(やめ|中止|キャンセル|いらない|不要|cancel|stop|abort|never ?mind)", re.I)


def classify_reply(text: str) -> str:
    """"go"（続ける）・"cancel"・"edit"（直しの指示）。"""
    t = str(text or "").strip()
    if len(t) <= 40 and CANCEL.search(t):
        return "cancel"
    if len(t) <= 40 and GO.search(t):
        return "go"
    return "edit"


def render(query: str, plan: dict, scale: dict | None, fallback: str = "") -> str:
    """チャットに見せる計画（Markdown）。fallback: 計画を作れず固定の検索語になった理由（あれば冒頭で知らせる）。"""
    def lines(items) -> str:
        return "\n".join(f"- {x}" for x in items) or "- （なし）"

    queries = plan.get("search_queries") or []
    purposes = plan.get("query_purposes") or []
    qlines = [f"{q}" + (f"（{purposes[i]}）" if i < len(purposes) and purposes[i] else "") for i, q in enumerate(queries)]
    note = f"> 計画を作れなかったため、固定の検索語です（{fallback}）。必要なら検索語を直してください。\n\n" if fallback else ""
    out = [f"## 調査計画（確認待ち）\n\n{note}**目的**: {plan.get('objective', query)}\n",
           f"**確かめる問い**\n{lines(plan.get('sub_questions') or [])}\n",
           f"**検索語**\n{lines(qlines)}\n",
           f"**情報源**: {'・'.join(plan.get('source_types') or [])}"]
    intent = plan.get("intent") or {}
    if intent.get("assumptions"):
        out.append("\n**前提**（違うものは直してください。前提のまま進みます）\n" + lines(intent["assumptions"]))
    if intent.get("questions"):
        out.append("\n**聞きたいこと**（答えると調べ方が決まります。答えが無ければ上の前提で進みます）\n" + lines(intent["questions"]))
    if scale:
        out.append(f"\n**規模**（問いの種類: {scale.get('kind')}）: 最大 {scale.get('rounds')} 周・検索 {scale.get('search_calls')} 回・"
                   f"1 周に本文を読む資料 {scale.get('fetch_per_round')} 件・出典 {scale.get('max_sources')} 件まで・読む深さ ×{scale.get('read_depth', 1.0):g}")
    out.append("\nこの計画で進めるなら「続けて」と返信してください。直したいときは、直す内容をそのまま書いてください"
               "（例: 「GitHub の実装例も調べて」「検索語から○○を外して」「前提の予算は 20 万円にして」）。やめるなら「やめて」。")
    return "\n".join(out)


def pending_from_meta(meta_json: str | None) -> dict | None:
    """assistant メッセージの meta から、確認待ちの計画（{query, plan, plan_fallback}）を取り出す。"""
    try:
        meta = json.loads(meta_json or "{}")
    except json.JSONDecodeError:
        return None
    item = meta.get("deep_plan") if isinstance(meta, dict) else None
    if isinstance(item, dict) and item.get("status") == "awaiting" and isinstance(item.get("plan"), dict) and item.get("query"):
        return item
    return None
