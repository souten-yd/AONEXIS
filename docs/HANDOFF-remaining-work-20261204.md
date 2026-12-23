# HANDOFF: 残作業の引き継ぎ（2026-12-04 朝・Claude Opus のセッションから次の AI へ）

利用者「残作業は記録しておいて別の AI が引き継ぎできるようにして。前からの残りも引き継げるようにして保存しておき…別 AI に変えるので引き継ぎ文書をリポジトリに記録して」（2026-12-04）。

**最初に読む**: `AGENTS.md` → `CLAUDE.md` → この文書 → 仕事ごとの HANDOFF（`HANDOFF-board-and-skills.md` など）。
決まりの要点（全部 `AGENTS.md`・`CLAUDE.md` に原本がある）: 報告は日本語・本番の checkout（app-strata）で pull/checkout しない・隔離の試験は `env -u CONTROL_DECK_CONFIG`・ゲートウェイの鍵やパスワードを表示しない・Codex の auth.json を開かない・Claude と Codex は定額だけ（API キーを作らない）・自分のアイデア・案件・未公開特許・購入した規格はローカル LLM だけ（クラウド・RunPod へ出さない。承認制にもしない）・本番のデータの変更と外からの取得は了承を得る・関門の最後の行の「合格」を確かめてからマージ・ControlDeck のマージと Release は関門を通せば尋ねずに進めて事後に報告。

関門の道具は `~/.local/share/controldeck-gate`（`echo "<worktree> <branch> <PR番号>" > q-N.txt; nohup ./queue.sh q-N.txt > q-N.log &`。最後に「判定: 合格」と「#N MERGED」が出たらマージ済み）。Release は `./deck.sh release-check` の合格の後に `gh release create ControlDeck_vX -R souten-yd/ControlDeck --target <sha> --notes-file ~/release-notes-vX.md`。本番は使われていない時間に自動で更新される。

---

## A. このセッションで動かしていた途中の仕事（引き継いだら最初に状態を確かめる）

| # | 仕事 | 場所 | 状態（2026-12-04 06:40） | 次の手 |
|---|---|---|---|---|
| A1 | 掲示板などの計画の記録（PR #911） | worktree `wt-board-plan`・branch `docs/board-skills-plan` | 関門を実行中（`q-911.log`） | 合格・MERGED なら済み。不合格なら理由を見て直し、流し直す（文書だけの変更） |
| A2 | RunPod の設定ページ（PR #912） | `wt-rpset`・`feat/runpod-settings-page` | 関門を実行中（`q-912.log`） | MERGED になったら v0.275 を Release（ノート: Settings に「外部の GPU（RunPod）」を新設・鍵は「API キー」の一覧にも・未確認は実際の RunPod）。本番に入ったら利用者に鍵の入力を頼む |
| A3 | この引き継ぎ文書（PR を作る） | `wt-handoff`・`docs/handoff-20261204` | 作成中 | 関門 → マージ |
| A4 | Noesis の世代のバックアップ（**PR souten-yd/Noesis#172 ができた・未マージ。確かめる点は PR のコメント**） | Noesis の worktree `/data1tb/ControlDeck/wt-noesis-backup`・`feat/backup-generations`（Noesis の開発 checkout は `/data1tb/ControlDeck/QnapNewsHub`） | Sonnet の担い手が実装中。PR を作るがマージはしない指示 | PR の差分を読む（SQLite はオンラインバックアップ API か VACUUM INTO で取っているか・QNAP の読み書き最小（保守の時間にまとめて・お休みモードで止まる）・戻す手順と月 1 回の戻す試験・診断）。試験を自分で走らせ、Noesis の関門（`noesis-gate.sh`）→ マージ → Noesis の HANDOFF の手順で Release。担い手が途中で止まっていたら worktree の差分から続ける |
| A5 | 段 0: 物差しの土台（**PR #914 ができた・未マージ。確かめる点は PR のコメント。基準の生の出力は `~/ControlDeck-評価/2026-12-04-段0-物差しの基準値-生出力.txt`**） | `wt-stage0`・`feat/board-stage0-metrics` | Sonnet の担い手が実装中。PR を作るがマージはしない指示 | 差分を読む（関門のログ・PR・試験の台帳を読むだけか・本番のデータに書かないか・数え方が計画 0 節どおりか）。試験 → 関門 → マージ → Release。**基準の値（過去 8 週）を `~/ControlDeck-評価/` に日本語で残す**（対策の前の基準。後で効果を言うために必須） |
| A6 | DeepResearch を QwenFN（qwen-flash-next）で比較 | 台本 `~/ControlDeck-評価/DeepResearch-比較スクリプト/`（chain_fn.sh・drive_m.py・metrics.py）。出力は一時の scratchpad の `fn_before.json`・`fn_after.json`（消えることがある） | 改善前（v0.273 の worktree `wt-drq-v273`）を実行中。続けて改善後（`wt-drq`）を自動で流す | 終わったら `metrics.py <出力.json>` で物差しを出し、Radiance の結果（同じフォルダの radiance-before/after.json）と表にする。出力が消えていたら chain_fn.sh を流し直す（1 回 20〜40 分・GPU を使う）。結果は評価書 `~/ControlDeck-評価/2026-12-03-DeepResearchの数値の根拠と文章の質.md` に追記 |

## B0. DeepResearch の照合（検証の段）の非効率を直す（利用者 2026-12-04「照合方法が非効率ではないか？確認して」→「次の AI に任せる」）

改善前（v0.273）の 12/02 の問いを QwenFN（qwen-flash-next・Strata）で流した記録（`~/ControlDeck-評価/DeepResearch-比較スクリプト/qwenfn-before.json`）と、Radiance の記録（同じフォルダの radiance-before.json）から数えた事実:

| | QwenFN | Radiance |
|---|---|---|
| 全体の時間 | 3,374 秒 | 2,584 秒 |
| LLM の呼び出し・1 回の平均 | 678 回・13.5 秒 | 1,062 回・5.2 秒 |
| 主張（原子） | 737 件 | 522 件 |
| 数値の無い主張 | 543 件（74%） | 350 件（67%） |
| 時間切れで照合しなかった（not_checked） | **240 件** | 0 件 |
| 同じ文から分かれた主張 | 200 文 → 567 件（1 文で最大 12 件） | 99 文 → 332 件（最大 12 件） |
| まとめて照合（バッチ） | 34 回で 250 件（1 回 7.4 件） | 42 回で 267 件（1 回 6.4 件） |
| 1 件ずつ照合 | 56 件 | 127 件 |
| 広い切り出しの再判定の対象 → 強くなった | 238 件 → **6 件（2.5%）** | 246 件 → 22 件（9%） |

非効率の中身（`backend/app/workflows/research_verify.py`）:
1. **並列の本数がモデルに合っていない**: Strata は同時に投げても伸びない（記憶の実測）のに parallel=4 で投げ、時間の予算（`verify_minutes`・既定 20 分）が待ちで溶ける。1 回 13.5 秒の大半は待ちと見られる（未測定）。
2. **プレフィックスキャッシュが効かない並び**: `_nli`・`_judge_batch` の prompt が「主張 → 引用先の本文（2,400〜9,000 字）」の順。本文を先に置き、同じ出典の主張を続けて流せば、同じ出典の 2 回目以降の prefill を使い回せる。
3. **事実の構造化（`structure_facts`・36 資料ぶん）が照合と同じ gate を取り合う**: 照合の判定には使わない（保存用）。照合の後へ回す。
4. **1 件ずつの照合が重い**（`_judge_single`）: 英訳 1 回＋引用先ごとに判定 1 回＋弱い判定なら引用先ごとに再判定 1 回 = 引用先 1 つで 2〜3 回、3 つで 4〜7 回。英訳は主張ごとに 1 回。
5. **原子化が細かすぎ**（`atomize` の指示「1 つの数値とその条件で 1 つ」）: 1 文が最大 12 件に分かれ、引用先が 2 つ以上・長い主張は、同じ文の原子がそれぞれ 1 件ずつ照合される。
6. **段が直列**: 原子化を全部終えてから照合を始める（QwenFN で 7 分 20 秒は照合ゼロ）。
7. **品質への害**: 時間切れの not_checked の数値は、#910 の「根拠の無い数値を外す」（`research_quality.ungrounded_numeric`）の対象になる。引用先の本文にそのまま在る数値は `_rescued_by_source` で残るが、表記が違うと正しい数値まで外れる。

**【実装済み（PR perf/verify-efficiency・12/04）】直し方の 1〜6 は実装した（内容は docs/implementation-status.md の 12/04 の項）。7 は見送り（枠 1 では仕事量が変わらず、重複の統合・重要度順の並べ替えが崩れる）。8 は未着手。実モデルでの前後の時間は PR に記載。**

直し方（案。前後で必ず測る。物差しは `metrics.py`・時間・呼び出しの回数・not_checked の数・外した数値の数・根拠の無い数値）:
1. 照合の並列の本数を、モデルの実際の同時処理数（`models_mgmt/parallel_slots` の空き枠。Strata は 1）に合わせる。
2. prompt を「出典の本文 → 主張」の順にし、同じ出典の仕事を続けて流す（Sly-Radiance は prefix cache を切らない決まり。Strata の prefix の再利用は確かめる）。
3. `structure_facts` を照合の後へ（または決定論の `facts_deterministic` だけにする）。→ 2026-12-23 に段ごと止めた（件数のほかに読む所が無かった）。
4. **文の単位で照合**: 同じ文（sid）・同じ引用先の原子は 1 回の呼び出しで判定する（567 件 → 約 200 文ぶん）。英訳は段落ごとにまとめて 1 回。
5. 広い切り出しの再判定は、数値・比較・結論（`claim_priority` が高いもの）だけにする。数値の無い一般の説明文はバッチだけ。
6. 時間切れの not_checked の数値は外さず「未照合」の印で残す（外すのは照合して not_found・unverifiable のものだけ）。
7. 原子化と照合を流れ作業にする（段落ごとに原子化が済んだものから照合へ）。
8. これが済んでから B1（Radiance と QwenFN の役割分担）を決める。照合の段が速くなれば、分担の結論が変わりうる。

## B. 次にやる開発（利用者の指示済み）

1. **DeepResearch のモデルの役割分担**（B0 の後に。QwenFN は書く段が速く質が少し上・照合の段が遅い。改善前の比較は B0 の表）（利用者 2026-12-04「モデル起因であれば、radiance で並列実行して良い部分と、QwenFN で高品質化すべき部分を分け、役割を分担することで、品質を保って高速化してほしい」）。
   - A6 の比較で、品質の差がモデルの差かを先に判断する（同じ版で Radiance と QwenFN を比べる）。モデルの差でなければ分担はしない。
   - 案: `backend/app/workflows/deep_research.py` の `complete` を段ごとに渡せるようにする。並列でよい段（計画・検索語・章ごとの下書き・主張の分解・英訳）は Radiance（並列のスロットが伸びる）、品質が効く段（統合・検証の判定・数値の書き直し `research_quality.strip_numbers`・最後の編集 `edit_sections`）は QwenFN。
   - 1 枚の R9700 を取り合うので、モデルの載せ替えの時間を必ず測る（`CLAUDE.md`「測ってから入れる」）。両方を同時に載せられるか、段の順に載せ替えるかで速さが変わる。
2. **12/02 の調査を新しい版で検証し直して保存**: 会話 `95b24a6f9902406a` のレポートを v0.274 以降の検証の段に通し、本番の「調査」へ `save_verified_research` で保存（本番のデータへの書き込みなので、保存の前に利用者へ一言伝える）。保存後に画面で出典の印と「外した数値」の一覧が正しく出るかを見る。
3. **DeepResearch の残り**: 「出典の付いた文の割合」（0.68 → 0.53 に悪化）を、#910 の最後の直し（編集で出典の印が消えた章は採らない）の後に測り直す・物理の用語の誤り（「スキンドープ」「透磁深度」）の校正は未対応・根拠の無い数値の再検索の予算 24 件では半分も届かない（上限か、検索結果を主張どうしで共有）。
4. **掲示板・スキルの台帳の段 1 以降**: `docs/HANDOFF-board-and-skills.md`・`docs/PLAN-board-and-skills.md`。議論の経緯は `docs/PLAN-board-and-skills-discussion.md`。
   - 段 1（掲示板）の設計は Opus 相当で。取得の番号に正本の世代・期限（lease）・claim_next・作業のブランチを「仕事の id＋取得の番号」で分ける・書く時点の検査・壊す試験（計画 10・11 節）。
   - **swarm の既定の変更**（利用者 2026-12-04「推奨で良い」）: 既定を「仕事の間で並列・仕事の中は 1 担い手か引き継ぎ・段階的に格上げ」へ。段 1 と一緒に入れる（`backend/app/commander/team_swarm.py`）。
   - 段 3 までに調べる: OpenCode のスキルの置き場・箱の中で仕事ごとにスキルを切り替えられるか・QNAP の書き込み量・今のスキルの台帳のデータの移し方（計画 5 節）。掲示板に書く内容の残る弱点（計画 9.5）。
5. **RunPod の実機確認**（鍵が入ったら。作成・削除・お任せ（`feat/runpod-lifecycle`）も同じ機会に: GPU 一覧の項目名・Serverless の gpu.pools・vLLM イメージのタグを確かめる。仕事の要求から `prepare` を呼ぶ配線と Pod の推論ノード登録は feat/runpod-auto-wiring で実装（PR 参照）。Pod の `--api-key`・`*.proxy.runpod.net` の応答・目録の印を付ける画面（API のみ）は実機で確認する）: Settings「外部の GPU（RunPod）」の「接続を確かめる」→ endpoint の同期 → 冷えた起動を待って推論が通る → 1 日の上限（**本番に 5 ドルを設定済み**・利用者の指示 2026-12-04）で止まる → 秘密の会話・閉じたチームでは使われない、を確かめる。試験はこれまで模擬だけ。

## C. 利用者の操作待ち（前からの残りを含む）

| 項目 | 何をするか | 何のため |
|---|---|---|
| RunPod の鍵 | #912 が本番に入ったら Settings「外部の GPU（RunPod）」か「API キー」の一覧で入れる | RunPod を使い始める（上限 5 ドルは設定済み） |
| DeepResearch を画面から実行 | AI アシスタントで深い調査を 1 回 | 「80 dB 超」のような根拠の無い数値が外れるか、出典の印と「？」の印が実際のレポートで正しく出るかを見る |
| 「表とグラフを読み直す」 | Knowledge の作り直しのダイアログで押す（規格と特許の 11 件） | 表とグラフの読み取りの改善を既存の資料へ当てる。終わったらグラフの読み取りを確かめる |
| QNAP の Noesis を 0.2.14 へ | QNAP で更新し、診断を送ってもらう | 正本（QNAP）の版を揃え、書き込みとメモリの改善を確かめる |
| サーバーモード | 本番の機械で 1 回だけ `sudo ./deck.sh service` | サーバーモードに切り替えられるようにする |
| 夜間の全体の試験 | `systemctl --user daemon-reload && systemctl --user enable --now controldeck-tests-nightly.timer` | 毎晩の全体の試験を有効にする（今は無効） |
| SteamOS の情報 | ゲーム用 PC（SteamOS）の情報を伝える（GPU・版・LAN での位置など） | 推論の機械・掲示板の機械として加える準備（前のセッションでの依頼。詳しい中身は記録が薄いので、利用者に何が要るかを確かめてから頼む） |

## D. 片付け（終わったら消す・`AGENTS.md`「ローカル評価の後片付け」）

- worktree: `wt-drq-v273`（A6 の比較が終わったら）・`wt-drq`（#910 はマージ済み）・`wt-runpod`（#909 はマージ済み）・`wt-cdlag`（古い）・A1〜A5 のマージ後のもの。消す前に `.venv` と `frontend/node_modules` の symlink を先に外す（remove が symlink の先を消す事故がある）。
- 一時の scratchpad の DeepResearch の中間ファイル（比較の結果を評価書へ移した後）。
