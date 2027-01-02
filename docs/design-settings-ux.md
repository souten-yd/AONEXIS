# Settings の作り直し: AI の項目の分類と名前（2026-12-04）

利用者の依頼（2026-12-04）:「Settings の中身や AI 項目の名前や設定も改めて刷新して」。

2026-11-29 の作り直し（`docs/research-models-settings-ux-20261129.md`）で、Settings は 3 つのまとまり・共通の部品・エキスパートの切り替えになった。
その後、推論の機械・RunPod・サーバーモード・スキルが足され、「AI」のまとまりは「足した順」に並ぶようになった。この文書は、AI の項目を
**利用者の問い（何を使う・どこで動かす・鍵・どう使う・何を守る）** で並べ直した設計と、棚卸し・調べた製品・名前の新旧の対照表を残す。

画面の並べ方・名前・見せ方だけを変えた。**バックエンドの API・保存先・値の意味は変えていない。**

## いまの姿（2026-12-26 の統廃合）

利用者「設定の統廃合をして分類や表示を整理整頓してわかりやすくして。関連する設定を散りばめずに集めて。大改造になっても良い」。
下の 1〜7 章は 2026-12-04 の設計の記録で、**分類と置き場はこの章が正本**（実物の正本は `frontend/src/features/settings/registry.ts`）。

決まりは 3 つ。

1. **1 つの値に、変える部品は 1 つ。** ほかの画面では、いまの値を見せて、その場所へ送る。
2. **案内だけの面を作らない。** 前の「この PC」「モデル」のように、押して先へ進むだけの面をやめ、部品をその面に直に出す。
3. **前の URL は全部生かす。** 面の id は変えず、無くなった id は `FACE_ALIASES` で今の面へ送り、場所が変わった面は 1 行で知らせる。

15 → 11 カテゴリ。2027-01-02 に「まかせ方」を足して 12（下の「まかせ方」。設計は `docs/design-one-computer.md` の 3 節）。

```
Settings（1100px〜 は、選んでいないとき「今の様子」）
├─ 自分
│   ├─ アカウント            /settings/account
│   ├─ 表示と操作            /settings/appearance
│   └─ 時計                  /settings/companion
├─ AI とニュース
│   ├─ まかせ方              まかせ方 prefs（ふだんはこの 1 枚）・くわしく: 早見表 ai-map・仕事の配り方 placement・別の機械 nodes
│   ├─ AI の使い方           入り切り aitasks・チャットと記憶 usage・調査 research・資料 library・開発 dev・AI チーム team
│   ├─ AI を動かす場所       この機械 models・外部の GPU runpod・クラウドの AI cloud・モデルの共有 modelshare
│   ├─ 鍵・守り・費用        守りと費用 guard・API キー keys
│   └─ ニュースと Noesis     /settings/news
└─ この機械
    ├─ 静かさと電力          性能と電力 gpu・ファンと温度 hardware・サーバーモードと画面 machine
    ├─ 予定と通知            自動の予定 schedule・通知 notifications
    ├─ 機能と拡張            オプション機能 features・拡張機能 extensions・スキル skills
    └─ 更新と管理            更新とバックアップ system・ユーザーと権限 users
```

- **まかせ方**（2027-01-02）: どこで・どのモデルで動かすかはおまかせにして、ふだん決める設定を 2 つ（休んでいる機械を起こすか・家の外の AI を使うか）にした。前に決めた指定は「自分で決めた物」に並び、1 押しでおまかせに戻せる（値を変えるのは今の部品。変える所を 2 つ作らない）。早見表・仕事の配り方・別の機械は消さずに「くわしく」へ移した（面の id と URL は同じ。面の `detail` の印）。くわしくの面は、まかせ方の下の一覧と、くわしくの面どうしの札から開く。まだ選んでいない人には、休んでいる機械の決め方を 1 回だけ聞く（選ぶまでは前の版のとおりに動く）。管理の権限が無い人には見えるだけ。
- **自動の予定**（新しい面）: 決まった時刻に動くもの・止まるもの（自動の更新・まとめ・お休み）を 1 日の帯で見て、そこで変える。前は通知・ニュース・機能・更新に分かれていた。行ごとの権限は前と同じ。
- **前の URL**: `/settings/compute` → この機械（models。2026-12-28 までの名前は「この PC」）、`/settings/placement` は 2026-12-28 から「仕事の配り方」（その前は入り切りへ渡していた）。4 章の表の URL も今までどおり開く。
- **仕事の配り方**（2026-12-28。約束は `docs/distributed-work.md`）: どの機械で動かすかを変える所は、この面だけ。上に機械の様子と任せられること、下に種類ごとの行（AI・Add-on・AI チーム・試験と確認・コマンド）。作業ごとの AI の割り当てと、「ほかの機械を使う」（許可を頼む・待つ・頼み直す・Add-on を選ぶ）は、ここの行から開く。前の「チャットの主の機械」もここの会話の行へまとめ、値が残る人にだけ、何に効くかと外す所を出す。入り切りの「動かす機械」と拡張機能の行には、今の値とここへの行き先だけを出す。
- **PC の姿**（入口「今の様子」・右の目次・入り切りの表）は `docs/design-lux-desktop.md` の 4.4。携帯は横の札のまま。
- **採らなかった案**: 機能ごと（ニュース・資料・開発）に大分類を立てる案は、GPU や鍵のように複数の機能にまたがる物の置き場が決まらない。全部を 1 枚に並べて検索だけで探す案は、名前を知らない人が探せない。

## 1. 棚卸し

Settings の中は 2026-11-29 の一覧（同文書 3.2）を元に、その後に足された物を加えた。Settings の外は今回あらためて洗い出した。
凡例: 頻度 = 高（週に何度も）／中（月に何度か）／低（入れたとき・困ったとき）。名前 = ○ 分かる／△ 中身が読めない／× 誤解する。

### 1.1 Settings の中の AI の項目（作り直しの前）

| カテゴリ（前） | 項目 | 中身 | 効く範囲 | 頻度 | 重なり | 名前 |
|---|---|---|---|---|---|---|
| AI アシスタント | アシスタントの名前 | 会話の画面の呼び名 | 全員 | 低 | — | ○ |
| | 会話の自動圧縮（＋圧縮を始める大きさ） | 長い会話を要約して続ける | チャットと OpenCode | 低 | — | ○ |
| | Deep Research の上限 | 根拠の量・レポートの長さ・制限時間 | 調査 | 中 | API キー › 調べる量 と役目が近い | △（置き場所が「アシスタント」） |
| | モデルごとに入れる量 | 窓から決めた量の表（見るだけ） | 調査・資料の検索・引き継ぎ | 低 | — | △ |
| | AI の記憶 | 覚えていること・承認待ち・全消去 | 自分 | 中 | — | ○ |
| API キー | クラウドの AI／特許・論文／調査／外部の GPU／開発 | 外のサービスの鍵 | この PC | 低 | RunPod の鍵は RunPod の面にもある（同じ保存先） | ○ |
| | 調査 › 調べる量（読むページ数・出典の上限） | **鍵ではない**。Deep Research の量 | 調査 | 中 | Deep Research の上限 | ×（鍵の並びにある） |
| 推論の機械 | 機械の一覧・追加・チャットの主の機械・直近の振り分け | ゲートウェイの振り分け先 | この PC | 低 | — | △（「推論」が利用者の言葉でない） |
| 外部の GPU（RunPod） | いまの RunPod・設定（鍵・1 日の上限・自動停止…）・手動で作る | 借りる GPU | この PC | 中 | Nexarch の「RunPod の設定」（同じ部品） | ○ |
| 開発（作業場） | 作り方・ディスクの下限・画面の記録・役割とモデル・開発対象 | OpenCode の箱の動かし方 | 開発 | 低 | OpenCode 設定の「開発ワークフロー」（同じ値） | △（「作業場」） |

### 1.2 Settings の外にある AI の設定

| 画面 | 項目 | API | 頻度 | 名前 |
|---|---|---|---|---|
| Models › LLM / VLM | モデルの登録・ロード・個別設定（コンテキスト・思考・量子化） | `/models/*` | 高 | ○ |
| Models › LLM 共通設定 | 既定のランタイム・起動するモデル・使っていないモデルを自動で止める | `PUT /models/runtime-policy` | 低 | ○ |
| | Add-on への GPU の譲り方（方針・載せ直し・貸す時間） | 同上（`addon_gpu`） | 低 | △ |
| | 同時にロード・VRAM マージン・モデルの載せ替え・保存場所（エキスパート） | 同上・`/models/libraries` | 低 | △ |
| Models › Embed / Reranker | 埋め込み・reranker の選択と導入 | `/models/retrieval*` | 低 | △（英語の略語だけ） |
| Models › TTS / ASR | エンジン・声・速さ・聞く言語・入力フィルター | `/speech/engines` | 中 | △ |
| Models › Frontier | プロバイダ（有効・モデル・データの扱い・月の上限・残高） | `/models/cloud/*` | 中 | △（「Frontier」） |
| | 外部への送信（呼び出し元ごと） | `PUT /models/cloud/egress` | 低 | ○ |
| Knowledge › 設定 | 取り込みの品質の既定（速い・標準・高品質・最高） | `/knowledge/ingest/quality` | 低 | ○ |
| Knowledge | 翻訳の順番待ち（待避・既定のモデル）・調査の自動保存（Deep だけ・全部・残さない。既定は Deep だけ） | `/knowledge/translate-queue-settings`・`/knowledge/research/settings` | 低 | ○ |
| Knowledge（画面なし） | 表専用 VLM・VLM の同時数・GPU 専有の最長時間 | `PUT /knowledge/ingest/tuning` | 低 | — |
| OpenCode 設定 | 役割とモデル・開発ワークフロー（箱・レビュー・Superpowers ほか）・接続先 | `/opencode/workflow`・`/opencode/settings` | 中 | △（製品名のまま） |
| Nexarch | チームの既定（リーダー・役割・保存先）・同時並列・上限で止まったら・自動で戻す・再開の文言・アカウント | `/commander/settings*`・`/commander/teams/{id}` | 中 | △（「担い手」） |
| Nexarch（画面なし） | トークンの上限（1 日・1 仕事） | `PUT /commander/teams/{id}` | 低 | — |
| 会話の画面 | 秘密の会話・会話ごとの記憶 | `/chat/conversations/{id}/confidential` ほか | 中 | ○ |

### 1.3 見つけた問題

| # | 問題 | 直し方 |
|---|---|---|
| S1 | AI のまとまりが「足した順」（アシスタント・鍵・機械・RunPod・開発）。何を使うか（モデル）が Settings に無く、どこで動かすかが 2 つのカテゴリに分かれている | 5 つの問いで並べ直す（2 章） |
| S2 | 「推論の機械」「開発（作業場）」「Frontier」は作り手の言葉 | 「別の機械」「開発（OpenCode）」「クラウドの AI」へ（3 章） |
| S3 | 調べる量（Deep Research の量）が API キーの中にある。Deep Research の上限は AI アシスタントの中。同じ機能の量が 2 か所 | 「機能ごとの AI › 調査」に 2 つを並べる。鍵の一覧には案内を残す |
| S4 | 守りの設定（外への送信・月の上限・1 日の上限・守る資料）が 3 つの画面に分かれ、いま何が外へ出るかを 1 か所で見られない | 「守りと費用」を足す。値は見るだけで、変える場所は 1 つのまま |
| S5 | 検索はカテゴリの名前と語にしか当たらない。項目の名前で探しても、どのカテゴリかしか分からない | 項目ごとの目録を作り、結果を「項目 — 場所」で出す。前の名前でも当たる（5 章） |
| S6 | 要対応（上限なし・上限に達した・機械が応答しない）は、その面を開くまで分からない | 左の一覧と面の切り替えに印を出す（常に出す。エキスパートの切でも） |

## 2. 調べた製品

2026-12-04 に公式の資料を読んだ（取れなかった所は「未確認」）。

| 製品 | 分類の軸 | 検索 | 詳細の隠し方 | 取り入れた点 |
|---|---|---|---|---|
| macOS System Settings／Apple HIG（Settings） | 機能の領域。アプリごとの設定はアプリ側 | サイドバーの検索欄（細部は未確認） | サイドバーの先に置く。モードは無い | 「一般的で変えにくい設定は設定画面、特定の作業だけに効く設定はその作業の中」→ モデルごとの設定・チームごとの設定は元の画面に残し、Settings は行き先を示す |
| VS Code の Settings エディタ | 機能の領域 × 範囲（User／Workspace）。先頭に Commonly Used | 打つたびに絞る。`@modified`・`@tag:advanced` などのフィルタ。項目の URL | `@tag:advanced` は探したときだけ出る | 検索は項目に当て、結果から項目へ直接飛ぶ。エキスパートの項目も結果に出し、札を付ける |
| Raycast | 製品の部品（General・Extensions・AI・Advanced…）。AI の下は Models & Providers・Chat・AI Commands・Personalization・Warnings… | ⌘F で設定・コマンド・拡張を横断 | Advanced のタブ | AI を「モデルと接続先」「機能ごと」「注意」に分ける形 |
| Home Assistant | 扱う対象（Devices & services・Automations・System…） | 未確認 | 長年 Advanced mode（利用者ごとの 1 つのスイッチ）。2026-05 に廃止の方針（理由: 無関係な多くの機能を 1 つの二値で隠す）→ 区画の折りたたみへ | 1 つのスイッチは「何が隠れているか分からない」。隠している項目の名前を面ごとに 1 行で出す（`ExpertHint`）のを続け、検索でも隠れた項目に当たるようにした |
| ChatGPT | Personalization（Memory）と Data controls を別の面に | 未確認 | — | 「覚えること」と「データの扱い」を分ける → 記憶は「チャットと記憶」、外への送信は「守りと費用」 |
| Claude | General・Account・Privacy・Billing・Usage・Capabilities・Connectors…（二次情報） | 未確認 | — | 費用（Usage）・守り（Privacy）・機能（Capabilities）・接続先（Connectors）を別のカテゴリに |
| LM Studio | モード（User／Developer。旧 Power User は統合）。読み込み時の設定はモデルごとの既定 | 未確認 | モード | モデルごとの設定はモデルの所に置く |
| Ollama（アプリ） | 項目が少ない（コンテキスト長・サインイン）。ほかは環境変数 | — | 環境変数 | — |
| Open WebUI | だれが決めるか（個人の Settings／Admin の Connections・Models・Interface…） | 未確認 | — | 「接続先（Connections）」と「モデル（Models）」を分ける |

出典:
<https://developer.apple.com/design/human-interface-guidelines/settings>・
<https://support.apple.com/guide/mac-help/change-system-settings-mh15217/mac>・
<https://code.visualstudio.com/docs/configure/settings>・
<https://manual.raycast.com/settings.md>・
<https://www.home-assistant.io/blog/2022/05/04/release-20225/>・
<https://contributors.home-assistant.io/blog/2026/05/26/advanced-mode-config-flow-deprecation>・
<https://help.openai.com/en/articles/7730893-data-controls-faq>・
<https://camp-claude.github.io/learn/settings-tour>（二次）・
<https://lmstudio.ai/docs/app/user-interface/modes>・<https://lmstudio.ai/docs/app/advanced/per-model>・
<https://docs.ollama.com/faq>・
<https://docs.openwebui.com/getting-started/quick-start/settings>

共通して見られた作法: ①対象の軸で分け、個人と全体を分ける ②最上位は利用者の言葉 ③普段使う物を先頭に ④詳細は別の段へ ⑤検索は項目に当て、結果から飛ぶ ⑥守りと費用は機能と別の面 ⑦その作業の中で効く設定はその作業の場所に。

## 3. 新しい分類と名前（2026-12-04 の時点。いまの分類は上の「いまの姿」）

設定は「まとまり › カテゴリ › 面 › 項目」の 4 段。カテゴリは左の一覧（携帯は横に流れる札）、面はカテゴリの中の切り替え。どちらも URL を持つ。

### 3.1 配置の図

```
Settings
├─ 自分と端末
│   ├─ アカウント                    /settings/account
│   ├─ 表示と操作                    /settings/appearance
│   └─ ニュースと Noesis              /settings/news       （記事・取得先・表示と好み・ためる・画像・Noesis）
├─ AI
│   ├─ AI を使う作業（何を動かすか） /settings/aitasks    （入切はここだけ。ニュースのモデル・メインの Noesis も。2026-12-23）
│   ├─ モデル（何を使うか）          /settings/models      → Models の各タブ・LLM 共通設定へ
│   ├─ 計算の場所（どこで動かすか）
│   │   ├─ この PC                   /settings/compute     → Models・GPU とファン・サーバーモードへ
│   │   ├─ 別の機械                  /settings/nodes       （前「推論の機械」。中身はそのまま）
│   │   ├─ 外部の GPU（RunPod）      /settings/runpod      （中身はそのまま）
│   │   └─ クラウドの AI             /settings/cloud       → Models › Frontier へ
│   ├─ API キー（外へつなぐ鍵）      /settings/keys
│   ├─ 機能ごとの AI（どう使うか）
│   │   ├─ チャットと記憶            /settings/usage       （前「AI アシスタント」。名前・圧縮・記憶）
│   │   ├─ 調査                      /settings/research    （Deep Research の上限＋調べる量）
│   │   ├─ 資料（Knowledge）         /settings/library     → Knowledge・Models へ
│   │   ├─ 開発（OpenCode）          /settings/dev         （役割とモデル・開発ワークフロー・作業場）
│   │   └─ AI チーム（Nexarch）      /settings/team        → Nexarch へ
│   └─ 守りと費用（何を外へ出さないか・いくらまで）  /settings/guard
└─ この PC の管理
    ├─ 通知                          /settings/notifications
    ├─ GPU とファン（性能と電力 /settings/gpu・ファンと温度 /settings/hardware）
    ├─ 機能と拡張（2026-12-20 に 4 つの面へ）
    │   ├─ オプション機能            /settings/features    （導入する物。状態と分類の札で絞る ?kind=…）
    │   ├─ この PC の動き            /settings/machine     （サーバーモード・画面表示・リモートデスクトップ）
    │   ├─ 拡張機能                  /settings/extensions
    │   └─ スキル                    /settings/skills
    ├─ ユーザーと権限                /settings/users
    └─ 更新とバックアップ            /settings/system
```

「→」は「いまの値を 1 行で見せ、押すと変える場所が開く」面（案内の行 `GuideRow`）。同じ値を 2 か所で編集させない
（2026-11-29 の決まり）ので、Models・Knowledge・Nexarch が持つ設定の編集の部品は Settings に置かない。

### 3.2 名前の新旧の対照表

| 前の名前（場所） | 新しい名前（場所） | 変えた理由 |
|---|---|---|
| AI アシスタント（AI） | 機能ごとの AI › チャットと記憶 | 調査と開発の設定を外へ出し、残る中身（名前・圧縮・記憶）を名前にした |
| AI アシスタント › Deep Research の上限（エキスパート） | 機能ごとの AI › 調査 › Deep Research の上限 | 調査の設定は調査の面へ。自動の切り替えと制限時間は普段も出す。文字数とトークンの上限はエキスパート |
| API キー › 調査 › 調べる量（読むページ数・出典の上限） | 機能ごとの AI › 調査 › 調べる量 | 鍵ではない。鍵の一覧には案内を残した |
| AI アシスタント › モデルごとに入れる量 | 機能ごとの AI › 調査 › モデルごとに入れる量 | 中身のほとんどが調査と検索の量 |
| 推論の機械（AI） | 計算の場所 › 別の機械 | 利用者の言葉へ。カードの題名（推論の機械）と中身は変えていない |
| 外部の GPU（RunPod）（AI） | 計算の場所 › 外部の GPU（RunPod） | 名前は同じ。置き場所を「どこで動かすか」へ |
| Models › Frontier（Settings に入口なし） | 計算の場所 › クラウドの AI（状態と行き先） | 「Frontier」は作り手の言葉。Models のタブの名前は今回は変えていない（未対応 U2） |
| 開発（作業場）（AI） | 機能ごとの AI › 開発（OpenCode） | 「作業場」より、使う画面の名前の方が辿りやすい |
| （Settings に無し）Models の各タブ | モデル（状態と行き先） | 「何を使うか」の入口を Settings に置く |
| （Settings に無し）Knowledge の取り込みの品質・翻訳 | 機能ごとの AI › 資料（Knowledge） | 同上 |
| （Settings に無し）Nexarch のチームの既定 | 機能ごとの AI › AI チーム（Nexarch） | 同上 |
| Models › Frontier › 外部への送信／月の上限、RunPod › 1 日の上限、判定シート | 守りと費用（見渡す面） | 守りを 1 枚で。変える場所は元のまま |
| Add-on への GPU の譲り方（Models） | 画像・音楽の生成へ GPU を譲る（計算の場所 › この PC の案内の名前） | 案内の行の名前だけ。Models の中の名前は変えていない |

### 3.3 普段とエキスパート

| 面 | 普段 | エキスパート |
|---|---|---|
| モデル／この PC／クラウドの AI／資料／AI チーム | 案内の行（いまの値・行き先） | — |
| 別の機械・外部の GPU・開発 | 前と同じ | 前と同じ |
| チャットと記憶 | 名前・圧縮のオン／オフ・記憶 | 圧縮を始める大きさ |
| 調査 | 量を自動で決める・制限時間・調査の動かし方（前の「調べる量」。2026-12-25 に量の欄をやめ、同時に使う本数・照合の時間・計画の確認だけにした） | 根拠の文字数の上限・モデルごとに入れる量 |
| 守りと費用 | 全部（守りは隠さない） | — |

要対応の印（切でも常に出す）: クラウドの AI が月の上限に達した／送る設定なのに月の上限が無い／RunPod が止まった・1 日の上限が無い／登録した機械が応答しない。
左の一覧のカテゴリ・面の切り替え・「守りと費用」の先頭に出す。印の元は既存の読み取り（`GET /models/cloud`・`GET /runpod`・`GET /inference-nodes`）で、設定を管理できる人だけが読む。

## 4. 移した項目の案内と URL の互換

| 前の URL | 開く所 |
|---|---|
| `/settings/memory`・`/settings/assistant` | 機能ごとの AI › チャットと記憶（「AI アシスタント は ここへ移りました」と 1 行で知らせる） |
| `/settings/nodes`・`/settings/runpod`・`/settings/dev` | そのまま開く（面の id として生きている） |
| `/settings/experience`・`/settings/hardware`・`/settings/gpu` | 2026-11-29 のまま |
| `/settings?extension=…`・`/settings/features?tab=extensions` | 機能と拡張 › 拡張機能（`/settings/extensions`） |
| `/settings/features?tab=skills` | 機能と拡張 › スキル（`/settings/skills`） |
| `/settings/features#feature-<id>` | オプション機能のその札（絞り込み中なら外して移動する） |

- 名前が変わった面（チャットと記憶・別の機械・開発）は、題名の下に「前の名前: …」を出す。
- 検索は前の名前（AI アシスタント・推論の機械・作業場・Frontier・温度管理・操作性）でも当たり、結果に「前の名前: …」と出す。
- 鍵の一覧の「調査」には「調査の動かし方は 機能ごとの AI › 調査 へ移しました」の案内。
- Models の共通設定の「ほかの場所にある設定」、会話の画面の記憶の案内は、新しい名前と URL に直した。
- `/models?settings=1` で LLM 共通設定のシートが開く（案内の行から直接開くために足した）。

## 5. 検索

- 目録は `frontend/src/features/settings/registry.ts` の `SETTINGS_ITEMS`（項目の名前・面・枠・前の名前・語・エキスパートかどうか・Settings の外の行き先）。
- 語を空白で区切り、全部の語が名前・前の名前・語・場所の名前のどこかに当たる項目を返す。全角／半角・大文字／小文字・空白は区別しない。名前に当たった物が先。
- 結果は右（携帯は下）に「項目 — 場所（AI › 計算の場所 › 別の機械）」の一覧。エキスパートの項目は札を付け、開くとエキスパートを入にする。Settings の外の項目は画面の名前を出す。
- 結果を開くと、その面へ移り、枠（anchor）があればそこまで送って 2 秒ほど縁を光らせる。
- 左の一覧は前と同じくカテゴリを絞る（中の項目に当たったカテゴリも残す）。Enter は最初の結果を開く。`/` で検索欄へ。
- 設定を足すとき: 面を足すなら `SETTINGS_CATEGORIES`、項目を足すなら `SETTINGS_ITEMS` に 1 行。

## 6. 実装の場所

| 物 | 場所 |
|---|---|
| 地図（まとまり・カテゴリ・面・前の URL・検索の目録） | `frontend/src/features/settings/registry.ts` |
| 枠（左の一覧・面の切り替え・検索の結果・移った知らせ・要対応の印） | `frontend/src/pages/Settings.tsx` |
| 面の中身 | `frontend/src/features/settings/` の各 `*Settings.tsx`（自動の予定は `ScheduleSettings.tsx`） |
| 守りと費用・要対応の判定 | `frontend/src/features/settings/GuardSettings.tsx` |
| 案内の行・要対応の印の部品 | `frontend/src/features/settings/primitives.tsx`（`GuideRow`・`AttentionMark`） |
| 受け入れの E2E | `frontend/e2e/settings-ux.spec.ts`（写しは `settings-ux-shots.spec.ts`） |

推論の機械のカードの中身（`InferenceNodesSettings.tsx`）は触っていない（Wake-on-LAN を足す作業 `feat/nodes-wake-on-lan` と分けるため）。
Knowledge の画面（`feat/knowledge-ux-overhaul`）と Nexarch の画面（`docs/nexarch-control-room`）も触っていない（Settings からは行き先を示すだけ）。

## 7. 未対応の点

- U1. 資料（Knowledge）と AI チーム（Nexarch）の面は行き先だけ。Knowledge と Nexarch の作り直しが終わったら、既定の値（取り込みの品質・チームの既定）を Settings で編集できるようにするかを決める。行き先の URL も、作り直しの後の画面に合わせて細かくする（いまは `/knowledge`・`/commander` の先頭）。
- U2. Models のタブの名前「Frontier」「Embed / Reranker」「TTS / ASR」は変えていない（Settings の案内では「クラウドの AI」「検索に使うモデル」「声のモデル」と呼ぶ）。Models 側の名前をそろえるかは別の作業。
- U3. 画面の無い設定（Knowledge の `ingest/tuning`・Nexarch のトークンの上限）は、今回も画面を足していない。
- U4. 解決（2026-12-23）。OpenCode 右上の設定とオプション機能の拡張スイッチを「開発（OpenCode）」に統合。役割と子エージェントはまとめて保存し、ワークフローは項目ごとに自動保存する。接続先は作業場のエキスパートで開く。
- U5. クラウドの AI の鍵は、API キーの 1 か所で入れる形になっている（Frontier は案内）。RunPod の鍵は API キーと RunPod の面の両方で入れられる（同じ保存先）。
- U6. 検索の目録は手で書く。画面の項目と目録のずれを見つける試験は無い（面の id が地図にあることだけ E2E で確かめる）。
- U7. 「この PC の管理」「自分と端末」の中身は 2026-12-04 には変えていない。機能と拡張の長さ（2026-11-29 の残した課題 D）は 2026-12-20 に下の節で整理した。

## 機能と拡張の整理（2026-12-20）

利用者「設定の機能と拡張画面のオプション機能が散乱してきたので、整理して。別のタブを作ってもいい」。

- **分け方は「何をする場所か」**: 導入する物（オプション機能）／入・切だけの機械の設定（この PC の動き）／manifest で足す拡張機能／スキル。前は 1 つのタブに、機械のスイッチ 3 枚 → 自動更新 → 7 分類 33 枚が縦に並んでいた。
- **オプション機能の一覧**: 先頭に絞り込みの札（状態＝すべて・要対応・更新あり・利用中／分類＝開発・AI の CLI・ランタイム・アプリ・音声・検索・道具）。要対応・更新ありの札は、あるときだけ出る。絞り込みは URL（`?kind=<分類>`）に持ち、ほかの画面（Models・モデルの案内・OpenCode の設定）からその分類へ直接リンクする。分類の語彙は backend の `features.registry.CATEGORIES`（増やしたら `FEATURE_CATEGORIES` と `FEATURE_KIND_CHIPS` にも足す）。
- **札の状態は言葉で出す**: 要対応（修復・復旧・初期設定）／利用中／切。未導入は右の「導入」のボタンが示すので札を足さない。色の点だけに頼らない。導入済みで壊れている機能があると、左の一覧と面の札にも要対応の印が出る（`useFeatureAttention`）。
- **個別の設定は札から 1 回**: 設定が別の画面にある機能は、札に「設定を開く（行き先）」を出す（`featureSettingsLink`: ランタイム → Models の LLM 共通設定、音声 → Models の TTS / ASR、OpenCode の拡張 → OpenCode の設定、AI の CLI → AI チーム、ニュースの画像生成・下ごしらえ → ニュース）。札の中で完結する設定は「詳細と操作」のまま。
- **毎日の自動更新**はたまにしか触らないので一覧の下へ移した。
- 採らなかった案: 分類ごとに面を分ける（面が 8 つ以上になり、320px で札が画面の外へ出る。`#feature-<id>` の行き先も分類ごとに変わる）／未導入の機能を畳む（初めて入れるときに 1 手増える）。
