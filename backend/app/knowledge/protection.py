"""守るデータ（自分のアイデア・案件・規格）の判定と、ローカル LLM だけに限る関門を 1 か所に集める。

利用者の決定（2026-11-29）: 「新しいアイデア（新規創出のアイデア情報）は絶対に外に出してはいけない。インターネットや API から
取ってきたデータは外に出ても大丈夫。AI アシスタントがロックされた時はローカル LLM 以外は使えない。規格データも外に出しては
いけない」。扱いは **守るデータはローカル LLM へは承認なしで使ってよい。それ以外（クラウドの LLM・会話に結び付けた例外・
書き出し）はすべて拒否**。AI の判断・指示文には頼らず、データを渡す直前の関数がここを呼ぶ。

守るデータ（保護データ）:
- (A) 利用者自身の発明・案件の情報: `app/patents/` の案件と、知識の patents の分野の **公開でない文書**（sensitivity != public）。
- (B) 規格: 知識の standards の分野の文書すべて。
- ai_use が local_only / prohibited の文書（利用者・規格の許諾判定が「外へ出すな」と決めたもの）。
公開の文書（patents の分野でも sensitivity=public）・インターネットや API から取った資料は守らない。

新しい LLM の呼び出し・道具・書き出しを足すときは、データを渡す前にここの `is_protected_*`・`require_local_for` を通す（AGENTS.md）。
"""
from __future__ import annotations

# 判定の本体は knowledge/access_gate（2026-12-20）。ここは旧い名前の再公開の窓口（判定を持たない）。
from app.knowledge.access_gate import (AUTO_LOCK_NOTICE, EXPORT_REFUSAL, LOCAL_ONLY_AI_USE, PROTECTED_SHARDS, REFUSAL, SECRET_KINDS,  # noqa: F401
                                       ProtectedLocalOnly, collection_has_protected_docs, is_local_endpoint, is_noesis_vault_shard,
                                       is_protected_collection, is_protected_doc, is_public_us_gov_standard, is_secret_collection,
                                       is_secret_doc, protected_collections, require_local_endpoint, require_local_for, sources_protected)
