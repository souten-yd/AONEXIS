"""Deep Research の「調査の形」を画面に渡す写し（設計: docs/design-research-shape.md §7）。

調査の結果（run_deep_research の戻り値）から、チャットの発言の meta.shape を作る。画面はこれを読むだけで、
表・図・前提を自前で組み立て直さない（報告の Markdown を読み直さない）。

- style: 使った調べ方・その理由・勧め（自動は勧めるだけ。切り替えるのは利用者）
- assumptions: ブレストの段が置いた前提（直して調べ直す元）
- comparison: 表（対象×項目）。セルごとに値・単位・時点・抜き書き・出典（会話の引用番号とホスト）
- graph: 鍵の概念のつながり。辺ごとに種類・説明・抜き書き・出典、概念ごとに事実

出典は、調査の中の連番（n）ではなく会話の引用番号（reference_id）で持つ。報告の本文と同じ番号になる。
"""
from __future__ import annotations

from urllib.parse import urlsplit

from app.workflows import research_budget as rbud
from app.workflows import research_compare as rcmp
from app.workflows import research_concepts as rcon

SUGGEST = {"suggested": "compare", "suggested_dig": "dig"}


def style_view(budget: dict | None) -> dict:
    """使った調べ方と勧め。budget は research_budget.record の形。"""
    b = budget or {}
    style = b.get("style") if b.get("style") in rbud.STYLES else "survey"
    reason = str(b.get("reason") or "default")
    suggested = SUGGEST.get(reason, "")
    return {"style": style, "label": rbud.LABEL[style], "reason": reason, "suggested": suggested,
            "suggested_label": rbud.LABEL.get(suggested, ""), "breadth": b.get("breadth", ""), "depth": b.get("depth", ""), "sure": b.get("sure", "")}


def _host(url: str) -> str:
    host = (urlsplit(url or "").hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _cite(key: str, index: dict, sources: list[dict]) -> dict:
    """資料の key → {ref, host, url}。番号が会話の出典に無ければ ref は空（画面は番号を出さない）。"""
    item = index.get(key) or {}
    n = item.get("n")
    src = sources[n - 1] if isinstance(n, int) and 1 <= n <= len(sources) else {}
    url = str(item.get("url") or src.get("url") or "")
    return {"ref": str(src.get("reference_id") or ""), "host": _host(url), "url": url}


def comparison_view(table: dict | None, sources: list[dict]) -> dict | None:
    if not table or not table.get("entities") or not table.get("attributes"):
        return None
    index = table.get("sources") or {}
    rows, unknown = [], 0
    for name in table["entities"]:
        cells = {}
        for attr in table["attributes"]:
            c = (table.get("cells", {}).get(name) or {}).get(attr["name"]) or rcmp.unknown_cell()
            known = bool(c.get("source_key")) and c.get("value") != rcmp.UNKNOWN
            if not known:
                unknown += 1
                cells[attr["name"]] = {"unknown": True, "note": str(c.get("note") or "")}
                continue
            cells[attr["name"]] = {"value": str(c.get("value") or ""), "unit": str(c.get("unit") or ""), "as_of": str(c.get("as_of") or ""),
                                   "quote": str(c.get("quote") or ""), **_cite(c["source_key"], index, sources)}
        rows.append({"name": name, "cells": cells})
    total = len(rows) * len(table["attributes"])
    return {"attributes": [{"name": a["name"], "unit": a.get("unit", ""), "compare": a.get("compare", "neutral")} for a in table["attributes"]],
            "rows": rows, "unknown": unknown, "total": total}


def graph_view(graph: dict | None, index: dict | None, sources: list[dict]) -> dict | None:
    if not graph or not graph.get("nodes"):
        return None
    index = index or {}
    edge_of = {e["to"]: e for e in graph.get("edges", [])}
    nodes = []
    for n in graph["nodes"]:
        e = edge_of.get(n["name"])
        link = None
        if e:
            link = {"relation": e["relation"], "label": rcon.RELATIONS.get(e["relation"], ""),
                    "sentence": rcon.SENTENCE[e["relation"]].format(a=e["from"], b=e["to"]) if e["relation"] in rcon.SENTENCE else "",
                    "explanation": e.get("explanation", ""), "supported": bool(e.get("supported")), "quote": e.get("quote", "") if e.get("supported") else "",
                    **(_cite(e.get("key", ""), index, sources) if e.get("supported") else {"ref": "", "host": "", "url": ""})}
        nodes.append({"name": n["name"], "level": n.get("level", 1), "parent": n.get("parent", ""), "why": n.get("why", ""), "link": link,
                      "facts": [{"kind": f["kind"], "label": rcon.KIND_LABEL.get(f["kind"], ""), "text": f["text"], "quote": f.get("quote", ""),
                                 **_cite(f.get("key", ""), index, sources)} for f in n.get("facts", [])]})
    return {"root": graph.get("root", ""), "nodes": nodes}


def build(query: str, res: dict, sources: list[dict]) -> dict:
    """発言の meta.shape。sources は会話へ登録した後の出典（調査の中の連番と同じ並び）。"""
    research = res.get("research") or {}
    plan = research.get("plan") or {}
    intent = plan.get("intent") or {}
    dig = research.get("dig") or {}
    from app.workflows import research_broad, research_budget

    view = style_view(research.get("budget"))
    return {"query": query, **view,
            "next": research_broad.next_questions(str(res.get("report") or "")) if research_budget.flow(str(view.get("style") or "")).overview else [],
            "assumptions": [str(x) for x in intent.get("assumptions") or [] if str(x).strip()][:5],
            "comparison": comparison_view(res.get("comparison"), sources),
            "graph": graph_view(res.get("dig_graph"), dig.get("sources"), sources),
            "skipped": {"compare": str((research.get("compare") or {}).get("skipped_reason") or ""), "dig": str(dig.get("skipped_reason") or "")}}
