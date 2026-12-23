# HANDOFF: 分散の掲示板・つまずきの知識・スキルの台帳

計画は `docs/PLAN-board-and-skills.md`（目的と物差し・既存の部品・段取り・修正事項・深掘り 3 回・利用者の決定）。**段が動いたら、この文書の「今の状態」と「次の手」を更新する。**

## 利用者の決定（要約。詳細は計画）
- 掲示板・つまずきの台帳・スキルの台帳は **Noesis の中**（正本は QNAP・写しは PC）。ControlDeck 内の独自のスキルの台帳は移したら消す。
- 知識は **生の記録＋整理の層** の 2 層。
- ダウンロードしたスキルは変えない。自作は統廃合・磨き込み可。使った結果を記録して再評価する。
- 物差し: 主 1 既知のつまずきの再発率、主 2 仕事あたりの外から見えた直しの回数と 1 回で通った割合。守り: マージ後の不具合・仕事あたりの費用・利用者の手。使わない: 時計の時間・コミット数・自己申告・LLM の採点・スキルの数。
- **日々の承認は 0**（「手間はなくして」）。自動の関門＋1 日のまとめ＋1 回の操作で戻せる巻き戻し。
- 外部の GPU は RunPod でローカル LLM（公開の重み）だけ。Noesis で秘密・守る資料の区分のデータは渡さない。区分の分からないものは渡さない。通信は家から始めるだけ。

## 順番（確定）
Noesis のバックアップ → 段 0（物差しの土台）→ 段 1（掲示板）→ 段 2（つまずき）→ 段 3（スキルの台帳）→ 段 4（学びの環）。RunPod は独立に先行（#909・v0.273）。

## 今の状態（2026-12-05）
- RunPod の組み込み: 済（#909）。実機の RunPod では未確認（鍵と 1 日の上限の設定待ち）。
- Noesis のバックアップ: 着手（Noesis の feat/backup-generations）。
- 段 0: 着手（ControlDeck の feat/board-stage0-metrics）。
- 段 1（掲示板）: 実装済み・PR 待ち（ControlDeck の feat/board-stage1 ＋ Noesis の feat/board-stage1）。Noesis: 板の表・API・claim（取得の番号＝世代<<32｜回数）・期限の回収・突き合わせ・書く時点の検査。ControlDeck: 送り箱（`backend/app/board/outbox.py`）・関所（guard.py）・MCP の道具 4 本（tools.py）・route_map の mcp-board。
- 段 1 の残り（2026-12-05・ControlDeck の feat/board-stage1-rest ＋ Noesis の feat/board-ui）: **Noesis の画面**（/board・要対応と仕事・スレッドの一覧・答える／閉じる／延長・機械と板の健康はエキスパート）・**通知**（人の答えが要る質問・期限切れ・隔離を、Noesis の診断の要対応〔area=board〕へ。新しい経路なし）・**自動の書き込み**（`backend/app/board/events.py`: 関門の記録から gate_attempt・merged、gh の読み取りで post_merge_fix を送り箱へ。1 分ごとの news_loop・uid 固定で冪等・権限が理由の死んだ手紙は 6 時間ごとに送り直す。関門の台本には触れない）・**延長の自動**（`backend/app/board/heartbeat.py`: 担い手が最近その仕事の道具を呼んでいる間だけ・合計 4 時間まで・断られたら止める）。試験: tests/test_board_auto.py。
- 段 1 の残り・最後の 3 つ（2026-12-05・ControlDeck の feat/board-stage1-final。Noesis 側は変更なし＝claim_next〔claim の task_uid 省略〕は実装済み）: **担当範囲の編集の阻止（6.3）**（`board/scope_guard.py`・`scope_hook.py`・`settings.py`。既定は警告＝記録だけ。`scope_mode=block` で止める。箱の Claude の PreToolUse hook〔`--settings` へ足す・フォルダは箱へ読み取り専用〕・OpenCode チャットの権限プラグインの evaluate・実行後の git 差分の監査〔全 CLI。シェルの書き込みも拾う〕。**Codex の hook は未実装**〔0.174 に PreToolUse はあるが設定の形と hook の信頼が実機で未確認〕＝監査だけ）・**swarm を claim_next へ**（`board/swarm_claim.py`。`CONTROL_DECK_BOARD_SWARM_CLAIM=1` か `data/board/settings.json` の `swarm_claim` ＋チームの swarm が入のときだけ。既定は切＝今のまま。配り手が決めた後に定義を送り→claim_next→違う仕事なら手放して名指し→断られたら待つ・使えなければ今まで通り。done で関門の completed・dropped で canceled。チームの区分が public のときだけ送る）・**env と cost**（`board/run_record.py`。実行の終わりに板へ。課金の種類・トークン・定額の上限の消費〔使用率と前回からの増え分〕・OpenRouter/Zen の金額・RunPod の今日の累計。秘密は載せず guard を通す。結び付かない実行は何も書かない）。試験: `backend/tests/test_board_scope_swarm.py`。
- 未対応（段 1 の残り）: Codex の hook・閉じた仕事の保管・ControlDeck 側の板の画面（いまは Noesis の画面だけ）・延長の登録は再起動で消える（メモリだけ。swarm の結び付きと範囲の登録はファイルで残る）・swarm の板の配り（claim）を使うには Noesis でこの機械に dispatch・gate の権限が要る（無ければ今まで通り配る）・env/cost は kind=env｜cost の記録（outcome の event ではない。Noesis の画面では既定で畳まれる）・定額の使用率の増え分は同じアカウントの前回の記録との差（初回は出ない）・RunPod は 1 日の累計だけ（実行ごとの按分なし）・本番での実機の確認（Claude の hooks が箱で実際に deny を返すか・swarm の claim の往復）は未。
- 段 2（つまずきの台帳）: 実装済み・PR 待ち（ControlDeck の feat/board-stage2-pitfalls ＋ Noesis の feat/pitfalls）。ControlDeck: `board/pitfalls.py`（指紋・出来事の集め方・送り・引き・再発率）・`pitfalls_tick.py`（**1 日 1 回**）・`./deck.sh pitfalls ingest|hint|rate`（MCP `board_pitfalls` は 2026-12-05 に廃止）・dev-metrics の再発率の列。Noesis: `pitfalls.py`（stumble を畳む整理の層）・`GET /board/pitfalls`・画面 `/pitfalls`。
- 段 3（スキルの台帳）: 実装済み・PR 待ち（ControlDeck の feat/board-stage3-skills ＋ Noesis の feat/skills-registry）。設計は `docs/design-skill-ledger.md`。向きは `ledger.mode`（既定 local＝今のまま）。**本番の移行は未実施**（司令塔が `/api/v1/skills/ledger/migrate`→`switch`→`finalize` の順に。先に Noesis で機械へ `skills` の権限を与える）。
- 段 4: 未着手。
- 推論ノードの板への参加（2026-12-19・feat/node-remote-ops）: 段 1（ノードの出来事を司令塔が kind=machine で書く・`models_mgmt/node_board.py`）は作った。段 2（板の仕事をノードが受ける）は `node_board.task_candidates` の土台と計画 13 節だけ。Noesis の画面の `node_*` の読み方は未着手（Noesis 側）。

## 次の手
1. Noesis の世代のバックアップ（オンラインバックアップ API か VACUUM INTO・別のディスク・N 世代・戻す試験・QNAP は保守の時間にまとめて）。
2. 段 0: 仕事の ID・関門の回数と不合格の理由・利用者の訂正の記録・マージ後 7 日以内の直しの検出・指紋と直しのコミットの結び付け。対策前の基準値を取る。
3. 段 1 の残り（画面・通知・関門の自動の書き込み・延長の自動・担当範囲の阻止・swarm の claim・env/cost は 12/05 に済み。上の「今の状態」）: 閉じた仕事の保管・Codex の hook・分かれた状態の 2 プロセスの突き合わせの試験・QNAP のディスク満杯の試験。機械の名前はつないだときの名前（hub_link.pair の name）なので、機械ごとに別の名前でつなぐこと。

## 段 2 の残り・注意
- 関門の添え書きの組み込み: 関門の実体（`~/.local/share/controldeck-gate/gate.sh`）はリポジトリの外。不合格のとき `./deck.sh pitfalls hint "<判定の理由>"` を呼んで出力を足す 1 行を、司令塔が gate.sh に入れる（ControlDeck 側は命令を用意しただけ）。
- 縮小（評価 ~/ControlDeck-評価/pitfalls-effectiveness-20261205.md）: 揺れの失敗（試験の台帳の揺れ・「揺れの新顔」だけの関門不合格）は台帳に入れない。添え書きは同じ指紋の完全一致＋直し（PR かコミット）ありだけ・最大 2 行。`./deck.sh pitfalls rate` が `~/.local/share/controldeck-gate/pitfall-hints.tsv`（時刻・PR・shown/none・判定）から「添え書きの回数」と「次の関門が 1 回で通った割合（出した／出さなかった）」を出す。8 週（4 週で点検）で添え書きが 5 回未満か差が無ければやめる。
- 指紋の源が増えるときは `pitfalls.collect` に足す（出来事＋直しの印を返す）。関門の理由には試験名が無いので、不合格の指紋は粗い（試験の指紋は試験のファイルまで入る）。
- Noesis の stumble を書けるのは post 権限のある機械（既定で持つ）。`ingest` は Noesis へ届くまで送り箱に残る。Noesis 側の整理の層はメモリ（再起動で畳み直し）。
- 次の手: 似た症状の埋め込み・整理の層の知識の札への昇格（段 4）・6〜8 週後に再発率が基準（過去 35 日: 60 回中 既知 10＝16.7%）より下がるか見る。

## スキルの台帳の移行（段 3）
`design-skill-ledger.md` の 3 節。権限 `skills` を `PUT /board/machines/<名前>` で与えてから。

## 権限の移行（段 1・Noesis 側の既定を絞った）
- Noesis で新しくつないだ機械の既定の権限は read・post・ask・claim だけ。**仕事を配る（task の投稿）機械と、関門・マージの出来事（outcome の gate_attempt・merged・post_merge_fix）を書く機械**には、管理者が Noesis へログインして `PUT /api/v1/board/machines/<つないだ名前>`（本文 `{"roles": ["read","post","ask","claim","dispatch","gate"]}`）で与える。MCP の担い手の機械は既定のままでよい（MCP は仕事の定義・関門の出来事を書けない）。
- 与える前に ControlDeck の配り手・関門が task や outcome を送ると、Noesis が rejected を返し、送り箱は「死んだ手紙」（理由つき）に残す。与えたあと、必要なら再投入する。本番の付与は司令塔が行う。

## まとめの鍵（2026-12-05）
Noesis の掲示板は、1 つの開発（PR・ブランチ・チーム・仕事）を 1 スレッドにまとめて見せる。鍵は本文の `work`（`pr:ControlDeck#964`・`branch:feat/x`・`team:t0001`・`work:任意`）。関門・直し・試験の出来事（board/pitfalls.py）には自動で付く。MCP の `board_post`／`board_ask` は引数 `work` で付ける。鍵の無い古い記録は Noesis 側が work_id などから補い、無ければ「その他」に入る。
