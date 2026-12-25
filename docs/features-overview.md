# 機能の一覧と注意 / Feature reference

README に書ききれない機能と、使う前に知っておくことをまとめています。機能・画面・API・ファイルの対応は、コードから作る [FEATURE-MAP.md](FEATURE-MAP.md) が正です。
What did not fit in the README, and what to know before relying on it. The generated [FEATURE-MAP.md](FEATURE-MAP.md) is the source of truth.

## 機械の番 / The machine

| | |
|---|---|
| 監視 / Monitoring | CPU・RAM・GPU・VRAM・温度・ディスク・通信を WebSocket で流す。AMD は `amd-smi`、NVIDIA は `nvidia-smi` で読む。しきい値を超えたら Webhook などへ知らせる。<br>Live over WebSocket. AMD GPUs via `amd-smi`, NVIDIA via `nvidia-smi`. Thresholds can notify a webhook. |
| アプリ / Apps | スクリプト・実行ファイル・サービス・URL を登録し、起動・停止・ログ・ヘルスチェックを行う。Linux は systemd のユーザーユニット、Mac は launchd で動くので、ブラウザを閉じても止まらない。<br>Registered apps run as systemd user units (launchd on a Mac), so closing the browser stops nothing. |
| 端末 / Terminal | tmux の上で動く。切断・再読み込み・サーバーの再起動の後も続く。スマホ用に補助キーの列、コピーと貼り付けの画面、履歴の帯がある。<br>Backed by tmux; survives reloads, drops and backend restarts. |
| リモート画面 / Remote desktop | guacd と xrdp。スマホではトラックパッドになる: タップで左クリック、長押しして動かすとドラッグ、2 本指のタップで右クリック、2 本指の上下でスクロール。Linux だけ。<br>guacd + xrdp, Linux only. On touch screens it is a trackpad: tap to click, hold and move to drag, two-finger tap for right click. |
| ファイル / Files | 許可した場所の中だけを見て、編集する。<br>Browse and edit inside the roots you allow. |

## Workflow

- ノードは 61 種類。アプリの操作、分岐、繰り返し、HTTP、Web の収集、ブラウザの操作、LLM、文書の検索、Deep Research、OCR、DB、SSH、Git、人の承認など。OpenCode を入れると `code.agent` が増える。
  61 node types, plus `code.agent` once OpenCode is enabled.
- 実行の前に、何も動かさずに流れを確かめる下見ができる。下書きの実行は公開した版と分かれ、ノード 1 つだけの再実行もできる。
  Dry runs have no side effects; draft runs stay separate from the published version; single nodes can be replayed.
- App Studio は、持ち出せる Workflow を `.pyz`（配布先に Python 3.11 以上が要る）か、単一の実行ファイルへ書き出す。全部のノードを持ち出せるわけではない。
  App Studio exports portable workflows to a `.pyz` (the target needs Python 3.11+) or a standalone binary. Not every node is portable.
- Project Lab は、自分で宣言したビルドと試験だけを動かす。 / Project Lab runs only the build and test profiles you declared.

## 手元の LLM / Local LLMs

チャット・Workflow・AI の担い手は、1 つの OpenAI 互換の口 `/api/v1/llm/v1` を使う。要求が来たモデルを起動し、KV キャッシュが足りないときは待たせる。
Everything talks to one OpenAI-compatible gateway, which starts models on demand and queues requests when the KV cache is full.

| ランタイム / Runtime | |
|---|---|
| llama.cpp | Linux は Vulkan と ROCm、Mac は Metal。GGUF ごとに、コンテキスト・KV キャッシュ・GPU への載せ方・サンプリングを持つ。<br>Vulkan and ROCm on Linux, Metal on a Mac. Each GGUF keeps its own settings. |
| OpenAI 互換の口 / Any OpenAI-compatible endpoint | 別に動かしているサーバーを登録する。<br>Register a server you already run. |
| Strata | 大きな MoE の GGUF を GPU 1 枚で動かすエンジン。追加で入れる。Linux だけ。<br>Opt-in engine for large mixture-of-experts GGUFs on one GPU. Linux only. |
| Maya | とても大きいモデル（約 96 GB の GGUF）用。追加で入れる。導入時に重みは取らない。Linux だけ。<br>Opt-in, for very large models; weights are never downloaded at install. Linux only. |
| Radiance / Sly-Radiance | AMD の GPU 用。root でない podman の箱で動かす。重みは自分で用意する。Linux だけ。<br>Opt-in rootless podman containers for AMD GPUs; bring your own weights. Linux only. |

### 外の GPU（RunPod） / External GPUs

API の鍵を入れると、条件に合う GPU を選んで Pod か Serverless を起動し、終わったら片付ける作り。1 日の上限額、Pod の数の上限、全部を止めるボタンはサーバー側で効かせる。使えるのは、公開の重みで、公開してよい区分の仕事だけ。**本物の RunPod での動作はまだ確かめていない**（模擬の試験だけ）。使うなら上限額を低くして始めること。

With an API key, AONEXIS is built to pick a GPU, start a Pod or Serverless endpoint and tear it down, under a server-side daily spend limit, a Pod cap and a
stop-everything button, for public-weight inference on public data only. **It has only been tested against a mock, never against the real RunPod.** Start with a low limit.

## 知識と調査 / Knowledge and research

```mermaid
flowchart LR
    U["手元の端末から上げる<br/>upload / register"] --> I["入口は 1 つ<br/>single intake"]
    I --> S{"判定シート<br/>policy sheet"}
    S --> R["PDF を段階で読む<br/>text → tables → vision"]
    R --> X["索引<br/>keyword · semantic · reranker"]
    X --> Q["検索・会話・調査<br/>with citations"]
    R --> T["全文の翻訳<br/>translation queue"]
```

- **判定シート / Policy sheet**: 資料ごとに、守る物か、手元の AI に読ませてよいか、外へ出してよいか、Noesis へ送ってよいかを決める。後の段は、その答えだけを見る。
  One verdict per document; every later stage reads only that.

| 資料 / Material | 手元の LLM / Local model | 外のモデル / Cloud model |
|---|---|---|
| 公開の資料 / Public material | 読める / yes | 読める / yes |
| 買った本 / Books you bought | 読める。会話に鍵がかかる / yes, and the chat locks | 読めない / no |
| 自分の未公開の発明 / Your unpublished inventions | 鍵のある会話だけ / only in a locked chat | 読めない / no |
| 購入した規格（ISO・IEC・JIS・ASTM・IEEE など） / Purchased standards | 読めない / no | 読めない / no |
| 契約で許された規格 / Standards licensed for it | 許された範囲で / as licensed | 読めない / no |

購入した規格を AI に読ませないのは、規約が禁じているため。人が画面で読むことはできる。理由は [standards-license-policy.md](standards-license-policy.md) にある。
Purchased standards stay away from every model because their licences forbid it; you can still read them yourself.

- **PDF**: 文字、表、図の順に、必要な分だけ重い読み方へ進む。図と表の読み直しは手元の画像モデルで行い、許された資料だけが対象。
  Reading escalates only as needed; the vision re-read uses a local model and only on documents that allow it.
- **翻訳 / Translation**: 本を丸ごと手元の LLM で訳す。原文は残し、止める・続ける・訳し直すができ、会話中は順番を譲る。
  Whole books, on a local model. The original is kept, and the queue yields while you chat.
- **特許 / Patents**: 案件ごとに段階・期限の目安・請求項・文献を持つ。AI の手伝いは手元のモデルだけで動く。期限は目安で、法的な助言ではない。
  Cases with stages, estimated deadlines, claims and references. AI help runs on local models only. Deadlines are estimates, not legal advice.
- **Deep Research**: 深さを選ぶ。さっと（会話の中で答える）・しっかり（数分の報告）・とことん（最長 10 分。論文や公式の本文まで読む）。結果は一覧・表・つながりの図から選べる。計画を立て、分けて調べ、足りない所を調べ直し、引用つきで書く。根拠を確認できない数値は本文から外し、外した物の一覧を末尾に出す。時間内に照合できなかった数値は、未照合と書いて残す。
  Pick a depth: quick (answered in the chat), standard (a report in minutes) or thorough (up to 10 minutes, reading papers and official documents), as a list, a table or a concept graph. Plans, searches in rounds, re-checks coverage and writes with citations. Numbers without support are removed and listed; numbers it ran out of time to check stay, marked as unchecked.

## コードを書く AI / Coding agents

| | |
|---|---|
| Nexarch | 一文で頼むと、チームリーダーが調べ、計画し、担い手へ分け、統合する。合否は AI の申告でなく、確認のコマンドの結果で決める。担い手は Claude Code・Codex・OpenCode。<br>A leader splits the work across Claude Code, Codex and OpenCode. Commands decide pass or fail, not the agent. |
| コンソール / Consoles | Claude Code・Codex・OpenCode・Gemini CLI を並べて動かす。アカウントを分けられ、使用量の上限で止まったら回復の時刻に続ける。中身は tmux。<br>Run the CLIs side by side with separate accounts; a console stopped by a usage limit continues when it resets. |
| OpenCode v2 | 追加で入れる。ゲートウェイにつながり、Workflow のノードにもなる。<br>Optional; wired to the gateway and available as a workflow node. |
| 作業用の箱 / Sandboxes | 担い手は、許可した宛先だけに出られる箱で動く。Linux は podman、Mac は `sandbox-exec`。Mac のほうが守りは弱い（[ROUTE-MAP-MACOS.md](ROUTE-MAP-MACOS.md)）。<br>podman on Linux, `sandbox-exec` on a Mac, where the walls are thinner. |

## 仲間 / Companions

- **News**: 好きな話題をチャンネルにして集め、朝と週のまとめを作る。 / Channels for your topics, with daily and weekly digests.
- **Noesis**: 別のリポジトリのニュースと知識のハブ。つなぐと一緒に検索できる。守る資料は送らない。 / A companion hub in [its own repository](https://github.com/souten-yd/Noesis). Protected documents are not sent.
- **Add-on**: 画像・3D の MediaForge、音の SonicForge などは別のリポジトリで、いまは一般に公開していない。自分で作るには [plugin-sdk.md](plugin-sdk.md) と [design-addon-platform-v2.md](design-addon-platform-v2.md)。
  MediaForge and SonicForge live in separate repositories that are not public at the moment. To build your own, see the two documents above.

## 計画だけの物 / Planned, not shipped

これから作る物は [ROADMAP.md](ROADMAP.md) にあります。まだ使えません。 / Plans live in the roadmap; none of them work yet unless the implementation log says so.
