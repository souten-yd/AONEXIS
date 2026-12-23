# Nexarch の AI チーム（C6）の設計

2026-11-27 利用者「AI チームを作りたい。どうしたら情報の橋渡しができるのか。リーダーはローカル LLM やフロンティアモデルを自由に設定したい。どういう形が使いやすいか。調査検討してブラッシュアップして」。

## 2026-11-28 devx: 画面・道具・守り・再開・モデル選び（計画のみ・未検証）

利用者（2026-11-28）の 7 つの要望（グラフィカルな画面・OpenCode の守り・道具の配分・停止と再開・モデルの選択肢・資料の受け渡し・検索の評価と改良）に対する計画。**この節を書いた時点ではコード・試験・画面・実機は未着手で、下の表の A〜F はすべて未検証**。実装が入ったら状態を書き換え、`docs/implementation-status.md` と `docs/HANDOFF-nexarch-devx.md` を同じコミットで直す。実装完了・試験成功を先取りして書かない。

### 作るもの（A〜F）

| # | 作るもの | 中身（要約） | 主に触る場所 | 状態 |
|---|---|---|---|---|
| A | チームの画面の作り直し | チームリーダーと担い手をアバターつきのカードと段（調べる→計画→実装→評価→統合→試験）で見せ、動いている所が控えめな動きで分かる（`prefers-reduced-motion` を守る）。文字は 1 行の要約だけにし、詳しい報告・差分・確認の結果・履歴は押して開く（ボトムシートか広がる枠）。エキスパートで今の細かい表示を全部出す。動いている・待っている（質問・許可・上限）・止まった（失敗・中断・閉じた）・終わったを、色・形・動きの 3 つで分ける（色だけに頼らない）。止まった・失敗・要対応はエキスパートを切っていても常に出す | `frontend/src/features/commander/`（`ConsoleTile.tsx` は別チームの担当なので最小） | 未着手 |
| B | 役割ごとのモデルの選択肢 | 役割の設定に、いつも見える「モデル」の選択肢を 1 つ置く。中身は使えるモデルを前もって抜き出して種類ごとにまとめたもの（ローカル・OpenCode の無料／Go・OpenRouter・Claude・Codex）。選べば CLI・接続は自動で決まる。アカウントを細かく選ぶのはエキスパートだけ | `commander/models.py`・`integrations/opencode/model_choice.py`・`TeamRoles.tsx` | 未着手 |
| C | 道具の配分と守り | 担い手の OpenCode に ControlDeck の MCP（`control_deck.research`・`knowledge_search` ほか、ふつうの OpenCode の会話と同じもの）を付ける（`_runtime_config(owner_user_id=…)`。チームを作った利用者の権限。作った利用者が分からないチームは付けない）。Claude・Codex の担い手にも同じ道具を MCP の橋渡しで渡す。読み取りの役割（explore・review）には書く道具を渡さない。箱（podman）と `--auto` は今のまま。チームの設定 `web_research` を担い手の Web の道具にも効かせる。チームに「閉じたチーム（ローカルだけ）」の切り替えを足す（入にすると、ローカル LLM 以外の担い手・外部のモデル・Web の調査を断る。既定は切） | `commander/team_runner.py`・`team_leader.py`・`integrations/opencode/provider.py`・`addons/agent_mcp.py`・`route_map.py` | 未着手 |
| D | 再起動・更新から自動で続きを再開 | ControlDeck の起動のとき、再起動で中断されたチームリーダーを自動で再開する（チームの設定「自動で再開」既定は入。1 チームにつき 30 分に 2 回まで。失敗が続いたら止めて通知）。中断された担い手の仕事も配り手が自動で配り直し、本文に「前回は途中で中断。worktree の変更はそのまま残っている。git status と diff を見て続きから」を足す。teams.json は原子的に書き、書き込みの直前に 1 世代のバックアップ（teams.json.bak）を残し、壊れていたら .bak から読む。保存の途中で落ちても前の状態が読めることを試験で確かめる。中断・自動の再開が一目で分かる印（要対応は常に出す） | `commander/teams.py`・`resume.py`・起動の処理・`TeamView.tsx` | 未着手 |
| E | 資料の受け渡しと worktree | 「チームリーダーに頼む」に「資料を添える」（/data1tb・/data2tb のファイル・フォルダを FilePicker で選ぶ）。選んだものは作業場所の `.nexarch/inputs/` から読み取り専用で見られるようにし（シンボリックリンクではなく、箱から見えるパスで）、チームリーダーにはパスの一覧だけを渡す。担い手の worktree を作るとき、作業場所の `.nexarch/`（依頼の全文・資料）が見えるようにし、`frontend/node_modules`・`.venv` が作業場所にあればリンクする。確認のコマンドに作業フォルダ（作業場所の中の相対パス）を指定できるようにする | `commander/team_runner.py`・`team_checks.py`・`TeamView.tsx` | 未着手 |
| F | チームリーダーの道具の説明 | `.nexarch/prompt-audit.diff` の `leader_mcp.py`・`team_leader.py` の塊を取り込み、道具の説明を実際の動きに合わせる（`AGENTS.md` の塊は入れない） | `commander/leader_mcp.py`・`team_leader.py` | 未着手 |

機能を損なわない条件（A）: 頼む・止める・再開・質問に答える・取り込む・引き継ぎ先を選ぶ、が今と同じ手数以内。ダーク／ライト・320px と 1280px。E2E はエキスパートの切と入の両方を撮る。

### 調査: 進み具合の見せ方の比較（2026-11-28）

読み方: 「特徴」はリーダーの `research(web)` が公式資料を読んで確かめた**事実**（2026-11-28。出典は各行の URL）。「採用したい点」はこの計画の**提案**で、まだ実装していない。「限界・注意」は読んだ範囲での注意で、**未確認を含む**。

| 製品 | 特徴（公式で読んだ事実） | 採用したい点（提案） | 限界・注意 | 出典 |
|---|---|---|---|---|
| Hermes Agent | ストリーム表示の TUI。実行の中断と方向転換。サブエージェントの設定 | 実行中の流れを 1 本の時系列で見せ、止めずに方向を変えられる操作を画面に置く | TUI 中心。チームの板・複数 CLI の横断は持たない（読んだ範囲） | https://github.com/NousResearch/hermes-agent |
| ChatDev | 2.0 は DevAll。1.0 の「仮想ソフト会社」は `chatdev1.0` ブランチ（ピクセル絵の会社の画面） | 役割を組織として見せる考え方（誰が何を担当しているかの地図） | **1.0 のピクセル画面を現行版と混同しない**。2.0 の画面は別物 | https://github.com/OpenBMB/ChatDev |
| MetaGPT | product manager・architect・project manager・engineer の役割と SOP（決まった手順と成果物） | 段の名前と成果物の型を SOP として画面の段に写す（今の explore／implement／review／hard の段と対応づける） | 役割と手順が固定で、モデルを横断して自由に割り当てる形ではない | https://github.com/FoundationAgents/MetaGPT |
| CrewAI | flows・state persistence（状態の永続化）・observability（観測） | 工程の状態と記録を画面に出す。再起動後の続きの表示の手本にする | Studio の具体画面は**未確認**（`/en/platform/crew-studio` はトップへ戻る）。Studio の画面を根拠にしない | https://docs.crewai.com/ |
| AutoGen Studio | ドラッグ＆ドロップの TeamBuilder。メッセージフローのグラフ・ライブ表示・停止。**prototype** | メッセージの流れ図＋ライブ＋停止の組み合わせ | prototype（API・画面が変わりやすい）。そのままは取り込まない | https://microsoft.github.io/autogen/stable/user-guide/autogenstudio-user-guide/index.html |
| OpenHands | agent-canvas: 会話・files・terminal・モデル管理を切り替える 1 画面 | 1 画面の中で会話・ファイル・端末・モデルを切り替える整理（詳細を開く枠の参考） | 単一エージェント中心。チームの板は持たない | https://docs.openhands.dev/openhands/usage/agent-canvas/overview |
| Devin | session tools: Progress に工程の詳細・commands・code・browser を統合 | 「進み具合」に工程の詳細と道具の実行（コマンド・コード・ブラウザ）をまとめて出す | 商用。画面の作りは参考にするだけ | https://docs.devin.ai/work-with-devin/devin-session-tools |
| Conductor | parallel-agents: 担い手ごとに独立した branch／worktree、レビュー | 並列の担い手ごとに branch／worktree を分け、レビューを並べて見せる（T4 と同じ方向） | 形態（クラウドかローカルか・料金・ローカル LLM の可否）は**未確認** | https://www.conductor.build/docs/concepts/parallel-agents |

この表から画面 A に取り込む順（提案）: (1) 段の流れとカード（MetaGPT の SOP・ChatDev の組織）→ (2) 動いている／止まっているの 3 つの印（Hermes・AutoGen のライブ）→ (3) 詳細を押して開く（OpenHands・Devin の統合表示）→ (4) 並列の branch／worktree とレビューの並び（Conductor）。色だけに頼らず、形と動きでも分ける。

### 検索（research）の評価と小改善の提案（2026-11-28）

このチームの調べもので `control_deck.research` を実際に使った結果（リーダーの記録）:

- **事実**: 複数の製品をまとめて調べる検索はノイズが多く、製品ごとの公式 URL を個別に読む方が有効だった。URL の本文は約 6000 文字で末尾が途切れた。`[R番号]` の形で出典を書くよう促しても、検索の返り値に番号が無いため対応づけられなかった。
- **提案（backend 担当へ。この節では未実装）**: (1) 検索の返り値の各項目に通し番号（`[R1]`…）を付ける、(2) ページを読む返り値に URL と取得日を必ず含める、(3) 長い本文は「続き（次の範囲）」の案内か範囲指定を返す、(4) まとめ検索より個別 URL を優先する案内を道具の説明に書く。効果（出典の対応づけの取りこぼし・読み直しの回数）と処理時間を測ってから入れる（`AGENTS.md`「機能を取り込む条件」）。

### 確かめ方（A〜F 共通）

- 集中の試験 → 関連の回帰 → `./deck.sh test` → `cd frontend && npm run build` → 実画面（320px・1280px、エキスパートの切と入）→ `env -u CONTROL_DECK_CONFIG ./deck.sh dev-check --base origin/main --skip-visual` が「合格」。
- 新しい道（C の MCP の配分・E の資料・D の自動の再開）は `backend/app/route_map.py` に書いて `./deck.sh route-map`。試験は目的と根拠を docstring に書き、`./deck.sh test-catalog` で重複を確かめる。
- D は「保存の途中で落ちても前の状態が読める」ことを試験で確かめる。A は止まった・失敗・要対応がエキスパートを切っていても出ることを E2E で確かめる。
- 効果と処理時間は実データの前後で測り、数字を PR に書く（`AGENTS.md`「機能を取り込む条件」）。

## 目標（2026-11-27 利用者「勝手に完成している状態を目指して欲しい。ユーザーの負担はない形」）

**利用者は目標を 1 行書くだけ。あとはチームが計画・実装・確認・レビュー・合流まで自動で進め、人は任意で見るだけ。**

- 人の確認は既定ですべて自動: 計画はそのまま板へ（通知だけ）、試験に落ちたら同じ担当に直させ（2 回まで）→ 強いモデルへ付け替え、上限なら空いているモデルへ、確認のコマンドと別系統のレビューを通ったら自動で合流。
- 合否はコードが決める（AI の「できました」を信じない）: Nexarch が確認のコマンドを担当の作業場所で実行し、通らなければ完了にしない。
- 止まらない・暴れない: タスクごとに新しい会話＋チームの前提を毎回渡す。タスクごとの試行回数・時間、チーム全体の費用（OpenRouter の月の上限など）に上限。超えたタスクだけ止め、他は進める。
- 安全: 作業は担当ごとの worktree とブランチの中だけ。本番に触らない。
- それでも利用者に聞くもの（最小）: 決まりで承認が要るもの（外部からの取得・本番データの変更・秘密）、付け替えも尽きて自動で直せないタスク（他は止めない）、目標そのものがあいまいなときの最初の 1 回の確認。
- 効果の測り方: 小さな目標で回し、「人が手を入れた回数」を数えてゼロに近づける。

## 調べたこと（要約。出典は末尾）

| 既存のもの | 情報の受け渡し | この環境に合うか |
|---|---|---|
| Claude Code agent teams（実験機能） | 共有タスク板（ファイル＋ロック）・受信箱（JSON ファイル）・名前宛ての SendMessage。リーダー 1＋メンバー | 形は手本。ただし Claude 専用でリーダーも Claude 固定 → 「リーダーを自由に」を満たさない |
| MCP Agent Mail | MCP の受信箱・送信箱・スレッド・ファイルの予約（助言）。Git＋SQLite | 受信箱とファイルの予約の考え方を参考に。登録の手順が弱いモデルの失敗点。ライセンス未確認なので取り込まない |
| Agent Deck（MIT）・Claude Squad（AGPL） | tmux と git worktree で並べるだけ（受け渡しは無い） | Nexarch がすでに同じ層（状態の判定・自動再開）を持つ。参考だけ |
| OpenCode・Codex・Gemini の subagent | 親が子を呼び、子の最後の返答だけが戻る | 1 つの CLI の中で閉じる。CLI をまたぐチームには使えない |
| Anthropic の multi-agent research | リーダー（強いモデル）＋メンバー（安いモデル）。指示は「目的・出力の形・使ってよい道具・境界」の 4 点 | 指示の形をそのまま使う。トークンはチャットの約 15 倍になる点に注意 |

弱いローカル LLM の注意（論文・実例）: 道具の選び間違い・引数の作り間違い・同じ呼び出しの繰り返し・長い文脈で崩れる。対策は「道具を少なく・引数を平らに・状態をモデルに覚えさせず板に置く・機械的な判断はコードで」。

## 方式の比較（橋渡し）

| 方式 | 確実さ | 文脈の消費 | 弱いモデル | 人が見て分かる |
|---|---|---|---|---|
| 画面へ直接送る・画面を読む | 低い | 大 | ○（道具不要） | ◎ |
| 共有のタスク板（ControlDeck が持つ） | 高い | 小 | ○ | ◎（画面に出す） |
| MCP の受信箱 | 中 | 中 | △（道具の呼び出し） | ○ |
| git の worktree・ブランチで成果物 | 高い | 小（差分） | ○ | ○ |
| 構造化した引き継ぎ（課題・受け入れ条件・報告の形） | 高い | 小 | ◎ | ◎ |

→ **中身は「タスク板＋構造化した引き継ぎ」、成果物は git、起こすのは画面への短い送信**、の組み合わせにする。どれか 1 つに頼らない。

## 推奨の形

### 1. チーム = Nexarch のコンソールの集まり＋タスク板

- **メンバー**: いまの Nexarch のコンソール（Claude Code・Codex・OpenCode のどれでも、どのアカウントでも）に役割（リーダー・開発・レビュー・調査など）を付けたもの。状態の判定（C2）・自動再開（C3）・使用率（C4）はそのまま効く。
- **タスク板**: ControlDeck が持つ（DB）。1 件 = 目的・受け入れ条件・担当ファイル・担当・状態（待ち・作業中・レビュー待ち・完了・差し戻し）・結果の報告（何をしたか・変えたファイル・試験の結果・残り）。**状態はここが正本**で、モデルの記憶に頼らない。
- **成果物**: メンバーごとの git worktree とブランチ（同じファイルの同時編集を構造で避ける）。担当ファイルが重なるタスクは板に入れるときに警告する。

### 2. 橋渡し = 3 つの道

1. **MCP の道具（主の道）**: ControlDeck の MCP に 4 つだけ足す。引数は平らな文字列。
   - `team_tasks`（自分の担当・待ちのタスクを見る）
   - `team_claim`（タスクを取る）
   - `team_report`（結果を報告する。形は決まった欄を埋めるだけ）
   - `team_post`（リーダー・メンバーへ短い連絡）
   リーダーは加えて `team_create_task`・`team_assign`・`team_review`（合格・差し戻し）。
2. **画面への短い送信（起こす道）**: 道具を呼ばない・呼べないときのため、Nexarch がコンソールへ短い文を送る（「タスク #12 を担当しています。板の内容: …。終わったら team_report で報告」）。タスクの本文も一緒に送るので、MCP が使えない CLI・弱いモデルでも動く。
3. **コードの見張り（LLM なし）**: Nexarch がメンバーの状態を見て、「入力待ちになった＝止まった」「報告が来た」「上限で止まった」をリーダーへ短く知らせる（リーダーのコンソールへ送るか、板の印）。誰が何をしているかの判断は、LLM ではなくコードが持つ。

### 3. リーダー = 好きなモデルのコンソール（推奨）＋必要ならループ

- **既定はリーダーも 1 つのコンソール**: OpenCode のコンソールなら、接続（＝アカウント）を選ぶだけでローカル LLM（ゲートウェイ）・OpenRouter の外部モデル（DeepSeek・Claude・GPT など）を自由に選べる。Claude Code・Codex のコンソールなら契約のプランで動く。**Claude・Codex は定額のログインだけで使い、API キー（従量課金）は使わない**（利用者 2026-11-28。鍵の環境変数を渡さず、Claude は `forceLoginMethod`・空の `apiKeyHelper`、Codex は `forced_login_method="chatgpt"` を付ける。上限で止まったときの引き継ぎ先は別の定額アカウントか OpenCode）。利用者はリーダーのコンソールで普通に話しかけて指示できる（使いやすさの要）。
- **弱いモデルをリーダーにする場合**: リーダーの道具は板の操作だけにし、状態の取得・起こす・完了の確認はコード（2-3）が肩代わりする。リーダーの仕事を「課題を板に書く」「報告を読んで合否を決める」だけにする。
- **後から足す: 自動のリーダー（ControlDeck 側の小さなループ）**: 板を読んで次の一手を選んだモデルで決める。夜間に人がいないときの運用向け。リーダーの形を後から差し替えられるよう、どちらも同じ板と道具の上に置く。

### 4. 画面（Nexarch の中）

- **チームを作る**: テンプレート（「開発＋レビュー」「調査 3 人＋まとめ」など）を選び、役割ごとに CLI・アカウント（＝モデル）・作業フォルダを選ぶ → まとめて開く。
- **チームの画面**: 左にタスク板（待ち・作業中・レビュー待ち・完了）、右にメンバーのタイル（状態・使用率・最後の行）。タスクのカードを押すと担当のコンソールが開く。
- **人が入る場所を 4 つに絞る**: 計画（最初のタスク）の承認・レビューの合否・差し戻し・担当の付け替え。上限の再開は自動。

## 追加調査（2026-11-27 午後: 提供元をまたぐ協調）

利用者「AI チームについて Reddit・GitHub などでさらに良い・柔軟な方法がないか。ローカル LLM・Claude・Codex・OpenRouter・OpenCode Go を横断的に協調させたい」。分かったこと（出典は末尾の追加分）:

- **リーダー任せの委譲は当てにならない**: 実測で、リーダー（Opus）にサブエージェントへの委譲を任せると 7 回中 0 回しか委譲しなかった。委譲は**板が割り当てて送り込む**方式（T1 の形）が確実。
- **提供元をまたぐ実例の多くは「共有の文書＋git＋人の確認」**: Claude が計画とレビュー、Codex が実装、Gemini が試験、の 3 社の例。最大の失敗は「通ったと言ったが実は通っていない」（環境変数が残った試験）・共有メモを読まないモデル。対策は「仕様を毎回プロンプトに全文」「完了報告にきれいな環境での出力を付ける」。
- **別の系統のモデルにレビューさせる（cross-model review）**: 同じモデルは同じ見落としをする。実装と違う系統（Claude ↔ Codex ↔ GLM）に「差分と受け入れ条件だけ」を渡して反論させる例が多い。指摘は助言として扱い、重大なものだけ差し戻す。
- **上限と費用**: 実例は「上限に当たったら次の CLI へ」。Nexarch は上限の検知と自動再開を持つので「回復を待つ」と「別のモデルへ付け替える」を選べるのが強み。自動で付け替える完成品は見つからなかった。同じ Opus でも素の Claude Code より OpenCode 経由の方がキャッシュの扱いで費用が大きく下がった実測がある。
- **役割と向き**: 計画・設計・レビュー＝Claude、定型の実装＝Codex（`codex exec`）、GLM は 1 関数の中は強く複数ファイルに弱い、ローカルは道具の呼び出しが弱い（1 ファイル・1 関数の下働き・要約に限る）。
- **協調の失敗の 1 位は同じファイルの同時編集**: 担当領域（レーン）と WIP 制限、worktree、試験を通ったものから 1 本ずつマージ。
- **人の関わり**: スマホへの通知（止まった・上限・報告あり）と、承認のボタン。tmux を Telegram・ntfy につなぐ OSS が多い（CCGram・Muxflow など）。
- **他の CLI を道具として呼ぶ MCP**（Chorus・PAL の clink・Codex の公式 Claude プラグイン・cli-orchestrator-mcp）: 「リーダーの CLI が別のモデルに相談する」形。成熟度は低いものが多い。Nexarch の板と並べて使える（後で `ask` の道具として）。

### 設計へ取り込むこと（効果の大きい順）

1. **検証できる完了報告**: 4 行報告に「確認: <実行したコマンドと結果>」を足して 5 行に。確認の行が無い・試験の行が空なら板で「未検証」の印を付け、合格を押す前に目立たせる。
2. **別の系統によるレビューを標準の段に**: 報告が来たら、実装と違う系統のメンバー（または指定のレビュー役）へ「差分・受け入れ条件・報告」だけを送るレビューのタスクを自動で作る（チームごとに入り切り）。系統は CLI と接続から決める（Claude／Codex／OpenCode の接続ごとのモデル）。
3. **割り当ては板が決める・上限で付け替え**: タスクに「担当の候補（順位つき）」を持たせる。担当が上限で止まったら、チームの設定で「回復を待つ（自動再開）」か「次の候補へ付け替えて送り直す」。実際にどのコンソール（どのモデル）がやったかを履歴に残す。OpenRouter は月の上限額（既存の cloud の上限）を超えたら候補から外す。
4. **大きさの目安で既定の担当**: タスクに大きさ（小＝1 ファイル・1 関数／中／大＝複数ファイル・設計）を付け、既定の候補を出す（小はローカルや定額の GLM、大は Claude・Codex）。利用者が変えられる。
5. **担当領域と WIP**: 担当ファイルが重なる作業中のタスクがあれば、送り込みを止めて確認を出す（警告だけでなく）。メンバーごとの worktree（T4）。
6. **通知**: 「入力待ちに戻った（止まった）」「上限で止まった」「報告あり」を ControlDeck の通知（スマホの Web Push など既存の通知先）へ。通知から板のタスクを開ける。
7. **相談の道具（後で）**: MCP に `team_ask(role, question)`。リーダーのコンソールから別の系統へ小さな質問・第二の意見。1〜6 の後、必要が見えたら。

## 進め方（段）

| 段 | 中身 | 状態 |
|---|---|---|
| T1 | タスク板と役割の印・担当への送り込み・画面からの報告の取り込み | 実装済み（#684） |
| T2a | 見張り（止まった・報告あり・上限）と通知、検証できる 5 行の報告 | 実装済み（#687） |
| T2b | 確認のコマンドを Nexarch が実行して合否（LLM なし）、タスクごとの会話のリセットとチームの前提、落ちたら自動で直させる（2 回まで → blocked） | 実装中 |
| T3 | 目標 1 行 → リーダーが決まった形の Markdown で計画 → 板へ自動で取り込み（承認なし・通知）。担当はコードが選ぶ（大きさ・空き・使用率・上限）、上限・blocked で付け替え、実行したモデルの記録 |  T3a 実装済み（ヘッドレスの担い手・上限の方針（待つ／引き継ぐ）・並列と配り手・チームの作業場所）。T3b 実装済み（チームリーダーの任命・既定のチームリーダー・目標から自動でチームを作る・役割と必要数・プライマリ／セカンダリと回復後の戻り・引き継ぎ先を選ぶ・モデルと考えるレベル・チームの保存先（team_root）・エキスパート表示）。T3c 実装済み（一文で頼む → チームリーダーが MCP の道具 `nexarch_team` で調べ・計画し・段（explore・implement・review・hard）で振り・評価・統合・試験する。下の「T3c の形」） |
| T4 | メンバーごとの worktree・担当ファイルの重なりで同時に送らない、別系統のレビュー（差分と受け入れ条件だけ）、確認とレビューを通ったら自動で合流 | |
| T5 | 費用・試行の上限、夜間の連続運転、相談の道具（MCP の `team_ask`）、MCP の板の道具（使えるモデルの近道） | |

確かめ方（各段の共通）: 小さな目標（例「Nexarch のタスク板に検索を付ける」）を回し、人が手を入れた回数・費用・時間・合否を `~/ControlDeck-評価/` に残す。

## T3c の形（2026-11-27 利用者「一文リーダーに依頼 → 調査・計画・振り分け・個別に実装と評価・統合して評価・試験。Opus が Haiku・Sonnet を使う流れの模倣。LLM は横断的に」）

- **状態は Nexarch、動かすのはチームリーダー（MCP）**: 計画・仕事・実行・結果は teams.json。チームリーダーは `nexarch_team` の道具（`team_status`・`write_plan`・`research`・`delegate`・`wait`・`read_result`・`run_checks`・`integrate`・`ask_user`・`wait_answer`・`report`・`finish`）で動かす。上限で止まったら別の endpoint（チームリーダーのセカンダリ）が `team_status` から続ける。
- **段の表（Opus の流れの模倣。役割の名前＝段の名前）**:

| 段 | 仕事 | 既定の割り当て（例） | 書くか |
|---|---|---|---|
| explore | 探す・読む・調べる（安い） | OpenCode（ローカル） | 読むだけ（チームのブランチの worktree） |
| implement | ふつうの実装・試験を書く | Claude sonnet | 仕事ごとの worktree＋ブランチで書く |
| review | 評価・レビュー（別の系列が望ましい） | Codex | 読むだけ |
| hard | 難しい設計・判断の要る不具合 | チームリーダー自身 | worktree で書く |

- **worktree**: チームのブランチ `nexarch/<team>`・仕事ごとに `nexarch/<team>-<n>`（git は `/` で入れ子にできないため `-`）・作業場所の `.nexarch-wt/` に置く。統合は `merge --no-ff`、競合は implement へ戻す。「取り込む」は元から git の作業場所だけ（PR は T4）。git でなければ `git_init`（既定 true）で `git init` して同じ形にする。
- **自動の流れ**: 依頼 → 調べる（explore）→ 計画（write_plan）→ 並列の implement → 結果と確認の合否を見る → integrate → 全体の確認（run_checks team）→ review → finish。finish しなければ最大 3 回再開、上限・落ちたときも再開。
- **設定**: `autonomy`（high＝聞かず判断を記録／ask）・`web_research`・`git_init`。呼び出しの履歴は道具の名前と成否だけ（本文・token は残さない）。

## 出典

- Claude Code agent teams: https://code.claude.com/docs/en/agent-teams
- Claude Code cross-session messaging: https://code.claude.com/docs/en/cross-session-messaging
- MCP Agent Mail: https://github.com/Dicklesworthstone/mcp_agent_mail
- Agent Deck: https://github.com/asheshgoplani/agent-deck
- OpenCode agents: https://opencode.ai/docs/agents/
- Codex subagents: https://developers.openai.com/codex/subagents
- Gemini CLI remote agents: https://geminicli.com/docs/core/remote-agents/
- Anthropic multi-agent research system: https://www.anthropic.com/engineering/multi-agent-research-system
- ローカル LLM の道具の失敗: https://arxiv.org/pdf/2510.00229v3 、https://arxiv.org/pdf/2602.18968 、https://dev.to/thlandgraf/four-failure-modes-youll-hit-running-a-local-llm-in-a-multi-step-agentic-loop-3kd9
- （追加調査）多モデルの実測と委譲 0 回: https://akitaonrails.com/en/2026/04/18/llm-benchmarks-part-2-multi-model/
- （追加調査）3 社の CLI で 1 つの案件: https://dev.to/wilddog64/i-ran-three-ai-agents-from-three-different-companies-on-one-complex-project-heres-the-909
- （追加調査）21 エージェントの失敗 3 つ: https://dev.to/seakai/the-3-failure-modes-we-hit-running-21-ai-agents-on-one-codebase-p09
- （追加調査）cross-model review: https://zackproser.com/blog/codex-reviews-claudes-diffs 、https://claude-codex.fr/en/advanced/cross-model-workflow/
- （追加調査）Chorus: https://github.com/homilabo/Chorus 、PAL MCP（clink）: https://github.com/beehiveinnovations/zen-mcp-server
- （追加調査）oh-my-opencode のカテゴリ別の振り分け: https://dev.to/rosgluk/oh-my-opencode-review-honest-results-billing-risks-and-when-its-worth-it-3ea
- （追加調査）スマホから操作: https://dev.to/alexeiled/ccgram-control-ai-coding-agents-from-your-phone-via-telegram-and-tmux-4jjd


## 使いながら見つけた直し（2026-11-28〜。`docs/ROADMAP.md` 方針 3）
ControlDeck の開発を本番の AI チームから回して、詰まった所・手間だった所をここに書き、開発機能の直しとして入れる。
- 2026-11-28: 実装の担い手に OpenCode の GLM（Zen・Go）を当てられなかった（選択肢に出ない・ゲートウェイでしか起動しない）→ チームの画面のない実行で Zen のモデルを使えるようにした。コンソールは未対応（断る）。
- 2026-11-28: 依頼が 4000 字までで、本物の仕様（5638 字）が入らなかった → 20000 字にそろえた。
- 2026-11-28: チームリーダーの Codex が 1 秒で落ちた（RLIMIT_FSIZE が Codex 自身の記録ファイルに効いて SIGXFSZ）→ 出力のファイルだけを見張る形に直した。
- 2026-11-28: GLM の担い手がローカル LLM の同時の枠に数えられ、調べものが終わるまで実装が始まらなかった → モデルで判定するように直した。
- 2026-11-28（チームリーダーの要望）: 担い手の出力の末尾が空のままで、進み具合が見えにくい（`_result`・`read_result` が実行中の live を読んでいなかった）→ wait・read_result に実行中の最後の行・道具・経過を返すようにした。待ちの仕事には、配り手が始められなかった理由（wait_reason）を返す。
- 2026-11-28（チームリーダーの工夫）: 確認のコマンドは 1 行・パイプや && なしなので、backend の中で流すには `env -C backend …` を使った。→ 確認のコマンドに作業フォルダを指定する欄を足すか、道具の説明に書く（未対応）。
- 2026-11-28（担い手の報告）: 箱の中で担い手の worktree の git と依頼の全文が見えなかった → 本体の `.git` を読み取り専用・worktree の分だけ書ける形でつないだ（`provider._git_worktree_mounts`）。

## 2026-11-28 品質の評価から足す改善（Claude）
評価の本文は `~/ControlDeck-評価/2026-11-28-AIチームのコードの品質と改善の案.md`（公開しない）。AI チームが作ったコードは、試験が厚く設計も筋が通るが、パス・引数の細部の守りの見落としが 2 回あり（チーム内のレビューは見つけなかった）、画面は文字が多く詰まりがちだった。似たプロジェクト（Spartito・Emdash・Orca・Local Deep Research ほか）と比べて、効果と重さで次を採る。

| 案 | 内容 | 状態 |
|---|---|---|
| A1 | チームの最終の review に、守りの点検表（パス・シンボリックリンク・秘密・権限・外部への取得・shell）を必ず掛ける（review の指示に入れる） | 済み（devx・Claude） |
| A2 | チームの finish の前に `./deck.sh dev-check` を流し、合格の行を結果に載せる。Claude の取り込みの前提にする | 済み（devx・Claude） |
| A3 | 既定の役割に、チームリーダーの引き継ぎ先（別の系列: GLM → 無料 → ローカル）を最初から入れる | 済み（devx・Claude） |
| A4 | 担い手の OpenCode の中の状態（最後の出来事・何を待っているか）をチームリーダーに見せる | 次 |
| A5 | チームの結果を差分つきで 1 画面にまとめ、Claude（人）が取り込む画面 | 次（devx の画面と一緒に） |
| S1 | 調べものの「速い形」（計画 → 並列の検索と取得 → 重複の除去 → 並べ替え → 要約）を担い手の道具に。効果（時間・質）を測ってから既定に | 次（測る） |
| S2 | 調べものの道具の説明に「全文を読み込まず必要な所だけ」を書く | 済み（devx・Claude） |
| X | 別の会社のモデルによる 2 つ目のレビューを毎回 | 見送り（Claude の取り込みのレビューで足りている・費用） |

## 2026-11-29 会話からチームへ（AI アシスタントとチームの間の口）

**利用者の要望（2026-11-29）**: 「今は一文しか話さないが、実際の使い方は、会話をしてチームに依頼するイメージ。AI アシスタントで色々話して、そのまま OpenCode で開発するか、AI チームに依頼するかを選べる。AI チームを選んだら、AI アシスタントで AI チームの進捗・結果の説明・質疑・修正依頼ができると良い。使いやすさ・UI/UX は Claude が開発。もっと良い方法があれば提案してマージして」。

### 今あるもの（T3c）と足りないもの
- 今あるもの: プロジェクトの会話（OpenCode で開発するモード）では、アシスタントの道具 `control_deck.nexarch_team_request`（一文で頼むとすぐ走る）と `nexarch_team_status`（状態の要約）が使える。
- 足りないもの:
  1. 「この会話で作る」か「チームに任せる」かを、利用者が選ぶ所が無い（モデル任せ）。
  2. 頼む前に依頼の中身を見て直す段が無い。会話の文脈が一文に潰れる。
  3. 会話とチームが結び付いていない。会話の画面に進み具合・質問・結果が出ない。チームの画面から会話へも戻れない。
  4. 会話から伝言・質問への回答・修正の依頼・変更の中身の説明ができない。

### 形（利用者の案に、Claude の提案を足したもの）
- **依頼書の下書きと確認（提案）**: 一文ではなく、会話の文脈から「目的・背景・受け入れ条件・範囲外・制約」の依頼書をアシスタントが書く。チームは**下書き**として作り、会話の画面のカードで利用者が読んで直し、「この内容で任せる」を押して初めて走る。費用のかかる長い仕事を、利用者の確認なしに始めない。
- **任せ方を選ぶ**: 会話の「＋」の中に **Nexarch のトグル**（アイコンのボタン。利用者「＋の中に Nexarch のボタンをトグルのアイコンボタンとして追加し、AI チームの入口に」）。入れると OpenCode のモードになり、入力欄に Nexarch の印が出る。その間の発言は、アシスタントが自分で書き換えず、会話をまとめて依頼書の下書きを作り、チームの状態・結果を道具で説明する（サーバーがその回に指示を付ける）。切れば、これまでどおり OpenCode でこの会話の中で作る。プロジェクトの無い会話では、作業場所を選ぶよう案内する。
- **会話のチームのカード（提案）**: 会話の入力欄の上に、その会話から頼んだチームのカードを出す。
  - 下書き: 依頼書（直せる）・「この内容で任せる」「やめる」。
  - 走っている: 今の段と最後の出来事。質問があれば、カードの中で答えられる。「チームリーダーに伝える」「止める」「チームの画面」。
  - 終わった: まとめ・変更の数・残り。「変更を説明して」（会話へ送る）・「チームの画面で取り込む」。
  - 取り込み（元のブランチへ入れる）は、チームの画面の利用者の操作だけにする。アシスタントの道具では取り込まない。
- **アシスタントの道具**（会話からの質疑・説明・修正）:
  - `nexarch_team_request`: 依頼書の下書きを作る（走らせない）。
  - `nexarch_team_status`: 計画・仕事の状態・質問（番号つき）・結果。
  - `nexarch_team_result`: 結果のまとめ・変更のファイル一覧・1 ファイルの差分（説明するため）。
  - `nexarch_team_message`: 次のどれか 1 つ。
    - 走っているチームリーダーへの伝言（note）
    - 質問への回答（answer）
    - 終わったチームへの追加の依頼（request）
    - 回答と追加の依頼は、利用者がこの会話でそう言ったときだけ送る（道具の説明と、会話の画面での確認で守る）。
- **結び付け**: チームに `origin = {conversation_id}` を残す（道具の鍵の実行の番号 → 発言の job_id → 会話）。`GET /commander/teams?conversation_id=` で会話のカードを引く。チームの画面からは「会話を開く」で戻れる。

### 段
- **CT1**（☑ 2026-11-29・v0.205）: 依頼書の下書き・確認して始める・結び付け・道具 4 つ・会話のカード（既定はたたんだ 1 行の札）・「＋」の Nexarch のトグル・チームの画面から会話へ。
- **CT2**（☑ 2026-11-29・v0.207）: チームの通知を押すと、依頼した会話（会話から頼んだチーム）かチームの画面のそのチームを開く。会話を開いている間の新しい質問・終わりは、知らせて札を開く。
- **CT3**（次）: 会話の無い依頼（チームの画面の一文）から会話を始める。会話の中に出来事の行（「チームが質問しました」）を残す。

## 2026-12-03 スウォーム（担い手の自動の増減・分割・fanout・受け渡し）

利用者（2026-12-03）「swarm 機能をつけて。今は controldeck の載っている推論 PC しか使っていないが、今後は司令塔を分離し、Mac mini M5 とゲーム用の PC を増強する。チャットは Mac で処理し、実質 2 台の API サーバとなる」。チームの設定 `swarm`（既定は切。切なら今までと同じ）。実装は `backend/app/commander/team_swarm.py`。

| 項目 | 設定・形 | 中身 |
|---|---|---|
| 設定 | `swarm`・`swarm_max`（既定 6・1〜8）・`swarm_day_tokens`（既定 300 万）・`swarm_task_tokens`（既定 60 万） | 画面のチームの操作（エキスパート）で切り替える |
| 増減 | 雛形 = 役割（primary・secondary の chain = CLI・モデル・アカウントの候補） | 待ちが増えると配り手が chain の「枠のある」担い手を起こす（`team_roles.pick_for_task`）。役割の数の上限は swarm_max まで広がる。空いた担い手は見回り（60 秒）で畳む（`reap`）。起きた担い手には `swarm: true` の印 |
| 枠 | ローカル LLM = ノードの空き枠・定額 = 1 アカウント 3 つまで・5 時間の上限で止まったものは使わない・閉じたチームは外のモデルを起こさない | 枠の数えは 1 つの部品（下） |
| 分割 | 担い手の道具 `team_split_task`（`control_deck.team_split_task`） | 子の仕事（親子・depends_on・担当ファイル）を板へ出す。配り手は依存の済んだ子だけを配り、子がそろうと親を「統合」の仕事として元の担い手へ戻す（子のブランチを親の worktree へ取り込む）。深さ 2・1 回 8 個・同じ仕事 2 回・元の仕事から 24 個まで |
| fanout | 仕事の `fanout`（1〜4・既定 1） | N 人が別々の worktree で解き、試験（team_checks）が合格のものから、複数残ればレビュー役が `採用: #番号` と判定して 1 つを採る（判定が無ければ試験の結果と変更の小ささ）。残りは `dropped`（理由を記録）・リーダーが元の run_id で読んでも採った仕事へ付け替わる |
| 受け渡し | 担い手の道具 `team_handoff`（`control_deck.team_handoff`） | 次の役割へ成果と引き継ぎの本文を渡す（新しい仕事。読むだけの役割は前の担い手の worktree を読む）。リーダーには時系列で知らせるだけ。連なり 6 回・同じ役割へは 2 回まで（往復の止め） |
| 守り | トークンの上限（1 日・1 仕事）・担当ファイルの重なりの守りはそのまま | 上限を超えたら増やさない（走っている仕事は止めない）。分割・fanout・受け渡しも断る |
| 再開 | 状態は teams.json の仕事（parent_id・depends_on・split・fanout_state・handoff_chain）とチーム（swarm_state）に持つ | 再起動の後も、依存の待ち・統合・fanout の採用が続きから進む |

### 空き枠の部品の形（複数の機械の構成へ向けて）

`backend/app/models_mgmt/capacity.py` の `node_slots(extra=None)` と `free_by_node(extra=None, in_use=None)`（同期）。ノードごとに
`{node_id, trust（local / home_lan / external）, kind（linux / mac）, models[], slots_total, slots_busy, latency_ms, healthy}`（`free_by_node` は `free` を足す）。
今は推論 PC 1 台（`node_id="local"`・`trust="local"`）だけを返す。枠の数え方は `parallel_slots.slots_of`（伸びないランタイムは 1）と
`swap_scheduler` の使用中の数を使い回す。Mac・ゲーム用 PC は同じ形の辞書を `extra` に渡して足す（`slots_total` が入っていればそのまま使う。
別の班の「複数の機械の構成」の設計案 `~/ControlDeck-評価/2026-12-03-複数の機械の構成の設計案.md` の形に合わせてある）。
スウォームは `team_swarm.nodes()` → `local_limit()`・`endpoint_room()` で読む。ノードを足したときに必要なのは、担い手の endpoint をどのノードの枠に数えるか
（今は `member_is_local` のものを local に数える）の対応だけ。

状態: 実装と試験（`backend/tests/test_commander_team_swarm.py`）あり。本番のチーム・実 CLI での実測は未（模擬の試験のみ）。


## 2026-12-10 Lean 4 の形式検証（検証の段）

**目的**: 合否を LLM でなく Lean の照合器が決める「検証の段」を足す（利用者の決定 2026-12-10「Lean 4 の形式検証を Nexarch に適用する」）。
LLM が書いた証明は Lean が機械的に照合するので、「通った」を信じる根拠が LLM の自己申告でなくなる。

**形**:
- 実行環境 `features/lean_toolchain.py`（機能「Lean 4（形式検証）」）: Lean 公式の Release（leanprover/lean4 v4.36.0 の tar.zst）を版・sha256 固定で
  `data/tools/lean` へ入れる（取得は約 0.6GB・展開後は約 3.2GB。利用者が「導入」を押したときだけ・自動更新に入れない・Mathlib は入れない）。
  elan は使わない（elan は別の配布元から toolchain を取りに行き、egress と sha256 の固定を通らないため。固定した toolchain の `bin/lean` を直接呼ぶ）。
- 仕様と証明の分離: 仕様のファイル（例 `Spec.lean`）は `def foo_spec : Prop := ∀ …` の形の命題の定義だけをリーダーが書き（道具 `lean_spec` が
  チームのブランチへ書いてコミットし sha256 を返す）、担い手は証明のファイル（`Proof.lean`: `import Spec` して `theorem foo : foo_spec := …`）だけを書く。
- 仕事の checks に `{"kind":"lean","spec":"Spec.lean","proof":"Proof.lean","theorems":["foo"]}`（`theorems` は名前の文字列か `{theorem, statement}`。
  statement の既定は `<名前>_spec`）。`spec_sha256` は delegate のときにコードが記録する。文字列のコマンドの checks と並べて書け、
  合否・失敗の分類・再挑戦（Lean の誤りの出力が担い手へ返る）・格上げ・same_failure の流れに乗る。
- 役割 `prove`（段 tier も prove。既定の割り当ては hard と同じ。前からあるチームで役割が無ければ hard の担い手を使う）。
- リーダーの道具: `lean_spec`（仕様を書いて固定）・`lean_check`（ファイル・本文を照合。where=run_id なら担い手の worktree の仕様が固定と違えば不合格）。
- 実行（`commander/lean_check.py`）: 読んだ bytes を実行ごとの一時フォルダへ写し、`lean -o` で仕様・証明をコンパイルし、`CdCheck.lean`
  （`example : <statement> := <theorem>` と `#print axioms <theorem>`）で照合する。箱は ControlDeck の podman（`--network none`・メモリ 4GB・pid 256・
  時間切れは箱ごと止める）。podman が無いときだけホストで rlimit つき（結果に sandbox=none）。shell=True なし・環境変数は PATH・HOME・LEAN_PATH・LANG だけ。

**ずるの防ぎ方（合否は Lean の終了コードと次の検査だけ。LLM を入れない）**:
1. 仕様は固定: 仕様のファイルの sha256 を checks に記録し、違えば不合格（証明のファイルだけ書き換えてよい）。未固定なら「実行できず」（確認の誤り扱い）。
2. 公理（`Lean.collectAxioms`）が propext・Classical.choice・Quot.sound だけ。sorry（sorryAx）・native_decide（ofReduceBool）・追加の axiom は不合格。
3. 禁止の語（コメント・文字列の中も数える）: sorry・admit・axiom・native_decide・implemented_by・extern・unsafe・opaque・macro/syntax/elab 系・
   `#eval`・IO・include_str・skipKernelTC など。マクロで `#print axioms` を差し替える・コンパイル時に任意の処理を走らせる・カーネルの検査を飛ばす道を塞ぐ。
   語の検査をすり抜けても 2 が止める（試験で検査を外して確かめている）。
4. import は Init・Std と仕様のモジュールだけ（Mathlib・Lean は不可）。
5. 型の照合: `example : <仕様の命題> := <定理>`。仕様より弱い主張・別の定理は型が合わず不合格。
6. **記法の乗っ取り**（2026-12-10 Opus のレビューで本物の Lean で再現）: 証明のファイルが `notation "foo_spec" => True` で仕様の名前を別の命題に読み替え、
   `theorem foo : True := trivial` で通してしまう穴があった。二重に塞ぐ。(a) 記法・名前の解決を変える命令（notation・infix 系・prefix・postfix・binop%・
   unop%・leftact%・rightact%・binder_predicate・notation3・unif_hint・export。local/scoped 付きも）を禁止語に足し、証明のファイルでは instance・attribute・
   deriving も禁止（照合の型クラスの解決を上書きさせない。仕様のファイルでは許す）。namespace・open ... in は同じファイルの中の見え方だけで害がない。
   (b) 照合（CdCheck.lean）を構文に頼らない形にした: `run_meta` で名前を**文字列から**（`String.toName`）作り、環境から定理（`thmInfo`）と仕様（Prop）の定数を引き、
   定理の型が仕様の定数と defeq でなければ throwError。公理も `Lean.collectAxioms` で集める（`#print axioms` の構文を使わない）。完全な名前だけで書き open しない。
   試験: notation・infix・hygiene 無効の 3 つの乗っ取り（語の検査を外しても型の照合で落ちる）、仕様と同名の定数を別 namespace に作る・`open ... in`・
   `@[reducible]`・def で書く・別の補題を証明する攻撃は全て不合格、正しい補題つきの証明（namespace + `open ... in`）は合格。
7. パスは作業フォルダの中の `.lean` だけ（realpath・リンク不可・300KB まで）。

**使いどころ**: 小さく大事な純粋な判断の関数（状態機械・電源断からの復帰・消してよい物の判定・境界の計算）だけ。普通のコード全般には義務付けない
（研究の測定でも仕様の証明の成功率はまだ低い。Verina で約 3.6%）。
**模型と本物のつなぎ**: C++ などの本物のコードとは、Lean の模型（`def`）の出力を固定した入力の表にして、implement に「同じ入力で同じ結果」を確かめる
突き合わせの試験を書かせてつなぐ。Lean の証明は模型についての保証で、本物との一致は試験が受け持つ。
**限界と次の手**: lake のプロジェクト（`lake build`）・Mathlib は未対応（導入は別の段）。仕様の書き方（正しい命題か）は人かリーダーの責任で、Lean は
「書かれた仕様を満たす」ことしか保証しない。担い手の既定（GLM・無料モデル・ローカル）は証明が苦手なので、prove の役割へ強いモデルを割り当てる設定が効く。
**出典**: 利用者の決定（2026-12-10）。Lean 4 の公式 Release（github.com/leanprover/lean4）・`#print axioms` の標準の公理（Lean 4 公式の文書）・
Verina（仕様つきの検証済みコード生成の評価。証明の成功率が低いことの根拠）。試験は `backend/tests/test_lean_check.py`。

## 2026-12-20 AI アシスタントで全ての制御（会話と Nexarch を同期）
利用者「ネクサークは AI アシスタントで全ての制御ができるか。ごちゃごちゃしない程度で。最終的にはネクサークで設定すれば良いが、基本は AI アシスタントで始めたらそこと同期してほしい」。
- 方針: 正本は teams.json の 1 つ。会話のカード・道具・画面は同じ関数を呼ぶ。会話には人を待つ 5 種と完了だけを出し、進行・報告・引き継ぎはカードの最新 1 行と「Nexarch で開く」に留める。詳細設定（全体の既定・コンソール・手動の板・RunPod の費用設定・削除）は Nexarch の画面に残す。
- 実装: 会話のカードに再開・取り込み・閉じる（2 段）・やり直し/外す。道具 nexarch_team_settings・会話の鍵の nexarch_team_roles（2 段）。code_team は会話に保存。判断待ちの印は全チーム横断。会話の LLM へ待ちの件数を回ごとに差す。
- 採らなかった案: SSE（取り直しは ETag の 304 で足りる）・進行行の会話への流し込み（行が爆発する）・設定の項目ごとの道具（1 本の settings で足りる）。
- 残り: 非コード会話の Nexarch の道具・利用量の表示・本番の件数での取り直し間隔の見直し。

