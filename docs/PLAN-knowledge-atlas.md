# 技術の体系（Knowledge Atlas）の計画（廃止の記録）

2026-12-11 作成の計画（国立国会図書館の技術図書から分野ごとに体系立てて知識を抽出する）は、2026-12-12 に利用者が構築と取得をやめ、
2026-12-13 に国会図書館専用のコードを削除した。元の計画の全文は git の履歴（`git log -- docs/PLAN-knowledge-atlas.md`）にある。
残した汎用の部品と削除の範囲は `docs/HANDOFF-knowledge-atlas.md`。

残っている部品が根拠として指す節（コード・試験の参照のための要約）:

- **§4.3 判定シートの種類 `public_domain`**: 保護期間満了の公開資料は区分を公開・AI 利用可・本文を持てる。許諾・裁定の資料は書誌だけ（本文を持たない）。
  実装は `knowledge/policy_sheet.py`（`B_ATLAS`）と `knowledge/intake.py`。
- **§11 処理の段**: P1.5 選別・P2 分割と現代語の層・P3 概念と知識の項目。実装は `atlas_worker`・`atlas_chunks`・`atlas_modern`・`atlas_queue`。
- **§12 知識の項目の確かさ**: A（引用の一字一句の照合）を必ず通す。B（旧単位・旧規格・刊行年の規則）で古さの候補に印を付ける。実装は `atlas_worker`・`atlas_rules`。
- **§14 概念の辞書**: jawiki のダンプから作る。実装は `knowledge/wiki_dump.py`。
