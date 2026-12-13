"""./deck.sh atlas — 技術の体系（Atlas）の台帳と測る口の CLI（HTTP を経ない・新しいルートは作らない）。

  ./deck.sh atlas backfill [--collection 名[,名]] [--kind book] [--dry-run]
      既存の文書を台帳へ積む。選別（P1.5）から通し、段の版が今と同じ段は飛ばす（版が違う段から後ろだけ作り直す）。
      --collection 省略（--kind も省略）は books。--kind book は種類が book の資料集すべて。積むだけで処理はしない（動いているサーバーの係が順に回す）。
  ./deck.sh atlas status [--json]
      台帳の状態の数と、1 冊ごとの測定（段ごとの時間・LLM の呼び出し数・文字数・項目の数・A で落ちた数・B で印が付いた数）。評価 E1 が読む。
"""
from __future__ import annotations

import argparse
import json
import sys

from app.knowledge import atlas_queue, atlas_store, store


def _stage_cell(m: dict, stage: str) -> str:
    row = (m.get("stage") or {}).get(stage)
    return f"{row['sec']}s/{row['calls']}c" if row else "-"


def status() -> dict:
    items = atlas_store.items()
    by_state: dict[str, int] = {}
    by_source: dict[str, int] = {}
    for i in items:
        by_state[i["state"]] = by_state.get(i["state"], 0) + 1
        by_source[i["source"]] = by_source.get(i["source"], 0) + 1
    totals = {"claims": 0, "a_failed": 0, "b_flagged": 0, "calls": 0, "chars": 0, "sec": 0.0}
    for i in items:
        m = i.get("metrics") or {}
        for k in ("claims", "a_failed", "b_flagged"):
            totals[k] += int(m.get(k) or 0)
        for row in (m.get("stage") or {}).values():
            totals["calls"] += int(row.get("calls") or 0)
            totals["chars"] += int(row.get("chars_in") or 0) + int(row.get("chars_out") or 0)
            totals["sec"] = round(totals["sec"] + float(row.get("sec") or 0), 2)
    return {"books": len(items), "by_state": by_state, "by_source": by_source, "totals": totals, "items": sorted(items, key=lambda i: i["seq"])}


def format_status(st: dict) -> str:
    lines = [f"本 {st['books']} 冊（状態: " + "・".join(f"{k} {v}" for k, v in sorted(st["by_state"].items())) + "／出どころ: " + "・".join(f"{k} {v}" for k, v in sorted(st["by_source"].items())) + "）",
             "合計: 項目 {claims}・A で落ちた {a_failed}・B の印 {b_flagged}・LLM {calls} 回・{chars} 字・{sec} 秒".format(**st["totals"])]
    lines.append("key | 状態 | 出どころ | 選別 | P2 | P3 | 項目 | A落 | B印 | 題")
    for i in st["items"]:
        m = i.get("metrics") or {}
        lines.append(" | ".join([i["key"], i["state"], i["source"], _stage_cell(m, "triage"), _stage_cell(m, "p2"), _stage_cell(m, "p3"), str(m.get("claims", "-")), str(m.get("a_failed", "-")),
                                 str(m.get("b_flagged", "-")), (i.get("title") or "")[:40] + (f"［{i['error'][:50]}］" if i.get("error") else "")]))
    lines.append("（各段は 秒/LLM の呼び出し数。トークンは文字数からの概算で --json の tokens_est）")
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="deck.sh atlas")
    sub = parser.add_subparsers(dest="cmd", required=True)
    bf = sub.add_parser("backfill")
    bf.add_argument("--collection", default="")
    bf.add_argument("--kind", default="")
    bf.add_argument("--dry-run", action="store_true")
    st = sub.add_parser("status")
    st.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.cmd == "backfill":
            out = atlas_queue.backfill(args.collection, args.kind, dry_run=args.dry_run)
            print(json.dumps(out, ensure_ascii=False, indent=2))
            if args.dry_run:
                print("（--dry-run: 台帳には積んでいません）", file=sys.stderr)
        else:
            data = status()
            print(json.dumps(data, ensure_ascii=False, indent=2) if args.json else format_status(data))
    except (store.KnowledgeError, atlas_queue.QueueError, OSError) as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
