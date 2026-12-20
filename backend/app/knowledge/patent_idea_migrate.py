"""既存の文書へ「自分の案件・アイデア」の印（meta.policy.patent_idea）を付ける移行。

入口（intake・特許の画面の保存）は今後の文書に自動で印を付ける。ここは **すでにある文書** のための後付けで、命令で流す
（既定は何もしない確認の表示。`--apply` を付けたときだけ書く。冪等）:

    ./deck.sh access-gate-migrate            # 付ける対象の件数と先頭を出すだけ
    ./deck.sh access-gate-migrate --apply    # 印を付ける

対象: 特許の分野の、公開でない文書のうち、特許の画面（patents/router の取り込み）が使う資料集 ``patent-literature`` のもの。
種類が idea / case の文書は印が無くても資料の区分が patent_idea になるので対象外。列（sensitivity・ai_use）は変えない。
根拠: 2026-12-20 利用者の決まり R4（自分の特許の案件とアイデアだけは、会話に鍵があるときだけ検索できる）。
"""
from __future__ import annotations

import json
import sys

from app.knowledge import store

COLLECTION = "patent-literature"
SHARD = "patents"


def _targets(conn, collection_id: int) -> list[tuple[int, dict]]:
    out = []
    for row in conn.execute("SELECT id, title, meta, sensitivity FROM documents WHERE collection_id=? AND sensitivity<>?", (collection_id, "public")):
        try:
            meta = json.loads(row["meta"] or "{}")
        except json.JSONDecodeError:
            continue
        policy = meta.get("policy") if isinstance(meta, dict) else None
        if isinstance(policy, dict) and not policy.get("patent_idea") and policy.get("kind") not in ("idea", "case"):
            out.append((int(row["id"]), meta))
        elif policy is None and isinstance(meta, dict):
            out.append((int(row["id"]), meta))      # 方針の無い古い文書も印だけは付ける（方針は列から読み替えられる）
    return out


def run(apply: bool = False) -> dict:
    ref = store.find_collection(COLLECTION)
    if ref is None or ref.shard != SHARD or not store.shard_path(SHARD).exists():
        return {"collection": COLLECTION, "found": False, "targets": 0, "applied": 0}
    conn = store.connect(SHARD)
    try:
        targets = _targets(conn, ref.id)
        applied = 0
        if apply:
            for doc_id, meta in targets:
                policy = dict(meta.get("policy") or {})
                if "protected" not in policy:      # 方針の無い古い文書: 列から読み替えた方針を書く（守る資料のまま・印を付ける）
                    row = conn.execute("SELECT sensitivity, ai_use FROM documents WHERE id=?", (doc_id,)).fetchone()
                    policy.update({"v": 1, "kind": "patent_literature", "shard": SHARD, "sensitivity": row["sensitivity"],
                                   "ai_use": row["ai_use"], "protected": True, "store_fulltext": True, "sensitivity_kept": False,
                                   "decided_by": "patent_idea_migrate"})
                policy["patent_idea"] = True
                meta["policy"] = policy
                conn.execute("UPDATE documents SET meta=? WHERE id=?", (json.dumps(meta, ensure_ascii=False), doc_id))
                applied += 1
            conn.commit()
        return {"collection": COLLECTION, "found": True, "targets": len(targets), "applied": applied,
                "sample": [f"{SHARD}:{d}" for d, _ in targets[:5]]}
    finally:
        conn.close()


if __name__ == "__main__":
    print(json.dumps(run(apply="--apply" in sys.argv[1:]), ensure_ascii=False))
