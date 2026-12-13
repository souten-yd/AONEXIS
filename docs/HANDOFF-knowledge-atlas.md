# 引き継ぎ — 技術の体系（Knowledge Atlas）

**2026-12-13 に、国会図書館（NDL）専用のコードを削除した**（利用者の決定「国会図書館関係のコードは不要」）。データは 12/12 に Noesis 側で消し済み。
この文書は、残した汎用の部品の一覧と、削除の記録だけを持つ短い記録である（元の長い引き継ぎは git の履歴にある）。

## 経緯

| 日付 | 決定 |
|---|---|
| 2026-12-11 | 国会図書館の技術図書から、分野ごとに体系立てて知識を抽出する計画を始めた（#1046〜#1054） |
| 2026-12-12 | 国会図書館は古すぎるので、知識としての構築とデータの取得をやめた。評価 E1 は 6 冊で打ち切り |
| 2026-12-12 | Noesis の国会図書館のデータを削除した |
| 2026-12-13 | ControlDeck の国会図書館専用のコードを削除した（この文書） |

## 削除したもの（2026-12-13）

- 画面: Knowledge の「体系」タブ（`frontend/src/features/knowledge/atlas/*`・`api/atlas.ts`）と、資料の詳細の入口にあった `ndl:<PID>` の本の分岐。
- 中継: `backend/app/knowledge/atlas_relay.py`（`/api/v1/knowledge/atlas/*` の 14 本）。
- 処理: `docextract.from_layouttext` 一式（NDL の layouttext の読み順・縦書き・段組）、`atlas_chunks.chunks_from_layout`、`atlas_worker` の Noesis の仕事の借り手
  （`ndl_p2_build`・`ndl_p3_run`・`handle_job`・`run_once`）、`hub_sync.tick` の atlas の枝、設定 `news.hub.atlas`・`HUB_ATLAS_KINDS`、台帳の借り手の記録。
- 分類: NDC・NDLC・NDLSH に依存した規則（`YEAR_RULE` の `timeless_ndc`・選別の `ndc_regex`・`FOCUS_FIELDS` の NDC・`ndc` の引数）。
- 見本・試験・文書: `backend/tests/fixtures/ndl/`、`test_knowledge_atlas_relay.py`、`frontend/e2e/knowledge-atlas.spec.ts`・`support/atlasMock.ts`、
  `docs/design-knowledge-atlas.md`・`design-knowledge-atlas-mock.html`、layouttext・借り手の試験。`docs/PLAN-knowledge-atlas.md` はこの記録と同じく短くした。

## 残した汎用の部品（NDL 以外の情報源にも使う）

- **台帳・処理の係**: `atlas_queue`（手元の本の台帳。待ちが無いときは眠り、足されたとき起こす）・`atlas_store`・`atlas_worker`（選別・P3 の抽出・A の引用照合・B の規則）・
  `atlas_llm`・`atlas_rules`（旧単位・旧規格・刊行年の規則）・`atlas_chunks`（本文からの分割と章）・`atlas_modern`（現代語の層）・`atlas_cli`（`./deck.sh atlas`）。
- **新旧字体・OCR**: `kanjivar`・`textproc`（一般の OCR・古い本の検索の正規化。`unified_search` の索引の fold も使う）。
- **判定シートの種類 `public_domain`**（保護期間満了の公開資料）と `intake` の対応。
- **概念の辞書**: `wiki_dump`（`./deck.sh wiki-concepts`）と Noesis の `/atlas/concepts/*`。
- **送り込み**: `backend/app/simbench/`（`noesis_push`・`ocw_push`）。Noesis の `/atlas/mentions`・`/atlas/concepts/lookup` を使う。

## 定期の仕事

- 起動時の `atlas_queue.queue_loop` は、待ちが無いとき `RESCAN_SECONDS`（300 秒）まで眠る。待ちが足されたとき（`_notify`）に起きる。止める環境変数は `CONTROL_DECK_ATLAS_LOOP=0`。
- Noesis の仕事を借りる atlas の定期の仕事（`hub_sync.tick` の枝）は削除した。以後、NDL が無くなったあとに空回りする定期の仕事は無い。

## 次の情報源を足すとき

OSTI・NTRS・OAPEN など（計画の §13 は git の履歴）。判定シート 1 部品（`intake`）で登録し、本文は座標の無い本文として `atlas_chunks.chunks_from_text` へ渡し、台帳（`atlas_queue.enqueue`）に積む。
座標つきのレイアウトが要る情報源が出たら、その情報源の形に合わせて変換を新しく書く（NDL の変換は削除済み）。
