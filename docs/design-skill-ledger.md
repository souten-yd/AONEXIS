# スキルの台帳の設計（段 3・2026-12-05）

計画は `docs/PLAN-board-and-skills.md` 3.4・10 の 7・12。Noesis 側は `Noesis/docs/PLAN-board.md` 末尾。利用者の決定: **台帳は Noesis の中（正本は QNAP・写しは PC）。AONEXIS 内の独自の台帳は、移したら消す。ダウンロードしたスキルは変えない・自作は磨き込み可・使った結果を記録して再評価・日々の承認は 0。**

## 1. どちらに何を置くか
| 置き場 | 持つもの | 理由 |
|---|---|---|
| **Noesis（台帳）** | 導入の記録（版・中身のハッシュ・出どころ・検査の要約と判定・許可の範囲・承認者）／足したスキル（custom）／更新の候補／精密検査の NG の確定／停止スイッチ／版の履歴／使った記録（板の skill_use）／評価（失敗の印・磨き込みの候補）／移行の写し | 複数の機械・複数の担い手で 1 つの記録を見る。QNAP が正本・PC は複製（既存の repl_log）。使った記録は新しい表を作らず板をそのまま使う |
| **AONEXIS（手元）** | スキルの本文（versions/）・隔離の置き場（取り込んだ中身・所見の全文 record.json）・検査（静的・LLM・箱・精密）・許可の判断の実行・担い手への配り（台本の除去・ハッシュ照合・読み取り専用）・外への通信の許可リストの強制・動いている実行の印・関所（content_guard）・MCP の 3 段 | QNAP では箱も LLM も動かせない。守る資料の指紋は手元にある。**守りは弱めない・動かさない** |
| 手元に残る一時の物 | `ledger.json`（向きのフラグ）・`ledger-cache.json`（最後に読めた写し・消してよい）・`ledger-overlay.json`（届くまでの停止・無効化）・`state.json.migrated`（退避） | 台帳ではない。overlay は届いたら台帳へ写して消える |

台帳へ書く道は `skills/ledger.py` の 1 本（registry の `_read_state/_write_state` がここを通る）。新しい経路は作らず、Noesis への通信は `news/hub_link.call`、使った記録は `board/outbox`。

## 2. 切り替えと既定
`<data>/skills/ledger.json` の `mode`。**無い間は local＝今の state.json で動く**。本番でこの PR を入れても何も変わらない。

## 3. 移行の手順と戻し方（本番の移行は司令塔が行う）
前提: Noesis の管理者が、この機械の連携の名前へ `skills` の権限を与える（`PUT /api/v1/board/machines/<名前>` に roles へ "skills" を足す）。
1. `POST /api/v1/skills/ledger/migrate`（apply なし）: 計画だけ。件数・Noesis の今の台帳との一致を見る。
2. `POST /api/v1/skills/ledger/migrate {"apply": true}`: state.json を Noesis へ写し、**台帳から読み直して digest を照合**。フラグは local のまま。同じ内容の再実行は何もしない。台帳に別の内容があれば `replace` が要り、直前の台帳は Noesis の `_snapshot`（5 世代）に残る。**やり直せる**。
3. `POST /api/v1/skills/ledger/switch {"to":"noesis"}`: 照合が合うときだけ向きを変える。state.json は `state.json.migrated` へ**退避（消さない）**。
4. 様子を見て `POST /api/v1/skills/ledger/finalize`: 退避の写しを消す（独自の台帳が残らなくなる）。
- **戻し**: `switch {"to":"local"}`＝台帳の今の中身を state.json へ書き戻して local へ（直前の state.json は `state.json.before-rollback`）。finalize の後でも戻せる（台帳が正本）。
- 状態は `GET /api/v1/skills/ledger`。

## 4. Noesis が止まったとき（計画 10 の 7）
読みは最後の写しで続ける＝今入っているスキルは配り続ける。書き換え（導入・許可・更新・取り込み）は、**ファイルを動かす前に**断る。停止スイッチと無効化（守りを強める向き）だけは手元に先に書いて効かせ、Noesis が戻った最初の書き込みで台帳へ写す。

## 5. 使った記録と再評価
- 渡したとき: `delivery.record_use` → 板の skill_use（outcome=delivered・run・agent・版）を送り箱へ（noesis のときだけ。止まっていても書ける・uid で冪等）。
- 終わったとき: 箱の Claude・Codex は、外への通信を断られたか（blocked）か ended を `record_result` で。成功・失敗は**客観**から Noesis が読む: 結び付いた板の仕事が completed なら success・failed なら failure・明示の結果（関門・箱の断り・MCP の board_post）が優先。つまずきとの結び付きは skill_use の `stumble`（指紋）と、同じ仕事の板の stumble。自己申告・LLM の採点は使わない。
- 再評価（Noesis `evaluate`）: よく失敗する（結果 5 回以上・失敗 3 回以上・4 割以上）・同じつまずきに 2 回以上結び付く、で印。自作には「磨き込みの候補」、ダウンロードには「見直し（変えない）」。印が変わったときだけ保存（QNAP の書き込み最小）。画面は Noesis の `/skills`。

## 6. 変えない・変える
Noesis は同じ（スキル・版）のダウンロード（git）の中身のハッシュの書き換えを断る（`immutable_version`）。自作（同梱・フォルダ）は上書きでき、rewrites が残る。**統廃合の自動化（整理係）は物差しが要ると示すまで作らない**（計画 11.3）。

## 7. 未対応
- 成功・失敗の客観の信号は、箱の Claude・Codex の通信の断りと板の仕事の状態だけ。OpenCode の job の終了・関門の結果を `record_result` へつなぐのは次の手。
- 署名つきの目録・試験配信・自動の巻き戻し（計画 3.4）は段 4（学びの環）。
- 定期の evaluate の呼び出し（月 1）は未配線（管理者の `POST /skills/evaluate` と機械の `/skills/ledger/evaluate` はある）。
