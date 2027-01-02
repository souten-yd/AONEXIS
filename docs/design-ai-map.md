# AI の早見表: どの作業が、どの機械・どのモデルで動くか（設計）

- 日付: 2027-01-02　関係: `docs/design-machine-roles.md` 4.3（割り当ての表）・`docs/design-settings-ux.md`（1 つの値に、変える部品は 1 つ）
- 依頼（利用者）: 「AI機能としては、各設定の割り当てが多くなってきたので、サマリーとして表形式で設定事項をまとめるよう依頼しているができているか？LLmの設定や、openCodeやAIアシスタントの設定などの複数PcやOpenRouterやフロンティアモデルが関わるネクサークなどが該当する。他にもあれば準備して欲しい。みやすくクールな感じで。」
- 今あるもの: 「入り切り」の表（1360px から。入切・自動の作業のモデル・機械だけ）、「仕事の配り方」、OpenCode・AI チーム・ニュース・クラウドの AI の各面。1 枚で見渡せる所は無い。「自動」と書いてある物が、いま実際にどこの何で動くかも分からない。

## 1. 1 枚で答えること

1. この作業は、いま頼むと **どのモデルが・どこで** 動くか（自動なら、選ばれる結果まで）
2. だめなときは次にどこへ行くか
3. 家の外（OpenRouter・Claude・Codex・RunPod）へ出るか、上限はいくらか
4. 変えるにはどこを押すか

## 2. 行（まとまりごと）

| まとまり | 行 |
|---|---|
| 会話と開発 | AI アシスタントの会話、題名・要約・圧縮、音声の聞き取り・読み上げ、画像を読む、OpenCode（作る・考える・子エージェント）、Claude Code、Codex |
| AI チーム（Nexarch） | リーダーと役ごとの担い手（計画・実装・評価など、設定にある役の全部）、確認のコマンドを動かす機械 |
| 調査と資料 | Deep Research、Web の読み取り、資料の読み取り（OCR・表・図）、埋め込み、並べ替え、翻訳・抽出、特許 |
| ニュース | まとめ・一言・下ごしらえ、Noesis |
| 作る | 画像・動画、音楽・効果音、物語など、Add-on ごとの AI と動かす機械 |
| そのほか | ワークフロー、外のアプリからのゲートウェイ、RunPod |

実装されていて AI を使うのに、ここに無い物を見つけたら足す。設定が無い物は出さない。

## 3. 列

作業｜入・切｜いま使う物（モデルと場所）｜選び方（自動か指定か）｜次の候補｜考えるレベル・文脈・並列・アカウント｜外へ出るか・上限。行を押すと、変える面のその項目が開く。

- 場所は札で出す（この機械・推論 PC・ゲーム PC・OpenRouter・Claude・Codex・RunPod）。場所ごとに色と印を 1 つ決め、ホームの機械の色と揃える。寝ている・鍵が無い・ログインが要る場所は、札がそう見える。
- 上に場所の札を並べ、押すとその場所を使う行だけに絞れる（「推論 PC を落とすと何が止まるか」が分かる）。
- 困る行（切・使えない場所の指定・鍵が無い・存在しないモデル）は上の「確かめる n 件」にまとめ、行にも印を付ける。

## 4. 置き場

設定 › AI の使い方 の最初の面「早見表」（`/settings/ai-map`）。ホームの「AI」の区画から 1 回で開く。値を変える部品は足さず、変える面へ行く。「入り切り」の面はそのまま残す。スマホでは 1 行＝1 枚の詰めた並び（作業名・モデル・場所の札の 2 段）にし、横へは流さない。

## 5. データ（`GET /api/v1/models/ai-map`。今ある設定を読んで並べるだけ。新しい保存・新しい通信は無い）

```ts
{
  places: { id: string; name: string; type: "machine" | "cloud" | "cli" | "gpu_cloud"; state: "ready" | "asleep" | "unreachable" | "no_key" | "login" | "off"; note: string;
            role: "command" | "standby" | "gaming" | "node" | null; can_wake: boolean }[];            // 手元の機械も入る（id は "local"、名前はホームと同じ）。role はホームの machines と同じ（機械でない物は null）。can_wake = 起こせる設定がある
  groups: { id: string; label: string; rows: Row[]; error?: string }[];          // error = まとまりごと読めなかった（rows は空）
  warnings: number;
  errors?: string[];                                         // 読めなかった元の設定の名前（その分は、無い物として並べている）
}
Row = {
  id: string; label: string; expert: boolean;
  enabled: boolean | null;                                  // 入切の無い物は null
  mode: "auto" | "fixed" | "inherit" | null; inherit_from: string | null;      // 従う先の行の id。mode は、rows のある親の行だけ null
  chosen: { model: string | null; place: string | null } | null;        // 指定した物
  now: { model: string | null; place: string | null; reason: string; ok: boolean | null } | null;     // いま頼むと動く物（分からなければ null と理由）。ok = いま動くか（false は動かせない、null はまだ確かめていない）
  fallback: { model: string | null; place: string; usable: boolean | null }[];      // usable = いま使えるか（分からなければ null）
  details: { label: string; value: string }[];              // 考えるレベル・文脈・並列・アカウントの呼び名
  outside: "never" | "allowed" | "always"; limit: string | null;
  edit: { to: string; anchor: string | null; where: string };
  warn: { kind: "off" | "no_key" | "asleep" | "unreachable" | "no_model" | "login" | "other"; text: string } | null;
  rows?: Row[];                                             // 役・作業ごとの子
  error?: string;                                           // この行は読めなかった（ほかの欄は空。warn も付く）
}
```

- 「いま頼むと動く物」は、本番の選び方の関数（ゲートウェイの振り分け・OpenCode・Nexarch の役の解決）をそのまま呼ぶ。同じ判断をここへ書き写さない。問い合わせのためにモデルを起動したり、寝ている機械を起こしたりしない。
- 手元の行き先は `node_router.look`（見るだけ）。ゲートウェイの `plan_with_wake` → `auto_spread.widen` と同じ部品で決めるので、表と本番は食い違わない（試験が、割り当て × 機械の様子 × 読み込み の組み合わせで突き合わせる）。
- `now.ok` は、場所だけ分かっていて動かせない行（従う先が動かない子の行・断る決まり）で false。まだ健康確認をしていない機械は null で、理由に「まだ確かめていません」と書く。
- 人が待っていない仕事（ニュース・Noesis・予定や出来事で始まるワークフロー `workflow:unattended`）は、寝ている機械を起こさず、名指しのモデルの代わりにも答えない。
- 割り当ての条件（ゲーム中でない・空きあり）に合わない機械は使わない。困りごとには数えず、`now.reason` に条件の名前を書く。
- AI チームの候補は、仕事を始めるときと同じ列（`usable_chain`）。特別な能力が要る仕事でだけ呼ぶ担い手は `details` の「その能力が要るときだけ」に出す。
- 寝ている機械を指定した行の `now.reason` は、起こして使うのか、ほかへ回すのかを言う。起こして使う決まりのときは困りごとに数えない（`warn` は null）。
- ゲーム中・配信中の機械は `places` では `unreachable`（`note` に「ゲーム中です」）。終われば使えるので `warn` は null にし、`now.reason` でどうなるかを言う。
- 「自動」がこの機械で動く行の `fallback` は、この機械が埋まっている・まだ読み込んでいないときに回る手元の機械（`auto_spread.helpers`）。いま受けられない機械は `model` が null・`usable` が false で後ろに並ぶ（起きたときに何が載っているかは、まだ決まっていない）。起動の直後でまだ確かめていない機械は `usable` が null。この機械がまだ読み込んでいなければ、空いている機械が `now` になり、この機械は `fallback` の最後。「1 台で」の設定なら空。
- `warnings` は `warn` のある行の数（子の行も 1 件）。従っている行の困りごとは、従う先の行にだけ出す。利用者が 1 つだけ切った自動の作業と、入れていない拡張機能は数えない。
- 権限は `settings.manage`。
- 鍵・アカウントのメール・宛先の IP は入れない。アカウントは画面で付けた呼び名だけ。

見本（docs/ui-mock-ai-map）は、本物の画面（設定 › AI の使い方 › 早見表）ができたので消した。
