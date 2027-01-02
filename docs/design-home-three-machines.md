# ホームの大改修: 3 台の機械・実行中の作業・分岐（設計）

- 日付: 2027-01-02　前の設計: `docs/design-home-redesign.md`（負荷を減らす仕組み・見た目の決まりは引き継ぐ。置き方はこの文書が新しい）
- 依頼（利用者）: 「改めて新しいPc構成になっているので、ホーム画面を適切な機能ごとに分解してワクワクするようなモダンなUI/UXとなるように大改修して。PC/モバイル共に最適化表示として。実行中の作業や分岐状況やPcの状況がわかるようにして。」
- 今のホームの問題: AONEXIS が 1 台で動いていた頃の形で、「この機械の GPU・CPU・RAM」が主役。司令塔の Mac が静かだと「0%」「未ロード」が大きく出るが、ほかの機械で何が動いているか・どれが寝ているか・作業がどこへ分かれたかは、どこにも出ない。

## 1. 開いて 3 秒で分かること（この順）

1. 何か私を待っているか（要対応・質問・承認）
2. 3 台は今どうしているか（動いている・空いている・寝ている・ゲーム中・つながらない）
3. いま何が進んでいて、どの機械へ分かれ、どこまで来たか

## 2. 機能ごとの区画

| 区画 | 中身 | 無いとき |
|---|---|---|
| **機械** | 機械ごとに 1 枚。役（司令塔・控え・ゲーム）、様子、GPU・メモリ、載っているモデル、いまの仕事、寝ていれば「起こす」。司令塔から各機械へ線でつながり、仕事が流れている間だけ線が動く | 1 台だけなら、その 1 枚を広く使う（線は出さない） |
| **作業と分岐** | 実行中の作業 1 件が 1 本の幹。分かれた仕事は枝になり、枝の先に機械・モデル・git の枝・進みを出す。終わった枝は幹へ戻る。会話・チーム・コード・コマンド・道具・生成・ほかの機械から頼まれた物を、同じ形で出す | 「いま動いている作業はありません」と、始める入口を 1 つ |
| **待っていること** | 要対応（今の AttentionCard の中身）。0 件なら場所を取らない | 出さない |
| **AI** | 使えるモデルと、速さ・並列・文脈。どの機械のモデルかを添える | 載っていないことは静かに 1 行 |
| **常駐アプリと Add-on** | 動いている物。落ちた物だけ目立つ | 出さない |
| **ニュース** | 先頭 1 件と続き | 出さない |
| **この機械の詳しい値** | CPU・RAM・通信・ディスクの線（今の SystemCard・FlowCard） | エキスパートか、機械の 1 枚を開いたとき |

## 3. 置き方

- **PC（1280×720 から）**: スクロールなしの 1 画面。機械と、作業と分岐が主役で、面積の 6 割以上。ほかは脇の列。1700px 以上では線（通信・電力）も足す。
- **スマホ（320〜430px）**: 1 列。最初の 1 画面に、様子のひとこと・機械 3 台・進んでいる作業の先頭が入る。機械は詰めた 3 枚を横に並べ（横スクロールにしない）、押すとその場で開いて詳しい値と操作が出る。枝は縦に伸びる線で描く。
- **タブレット（768〜1279px）**: 2 列で縦に流す。

## 4. データ（`GET /api/v1/home/summary` に 2 区画を足す。新しい取得口・新しい通信・裏で回るループは作らない）

どちらも既存の覚えた値を読むだけ。機械へ新しく聞きに行かない・寝ている機械を起こさない。宛先・IP・MAC は入れない。

```ts
machines: {
  items: {                         // 並びは 手元 → 控え → ほか → ゲーム（同じ役の中は登録の順）
    id: string;                    // 手元は "local"、ほかは登録の id
    name: string;                  // 見せる名前（手元は製品名。"Mac mini" など）
    here: boolean;
    role: "command" | "standby" | "gaming" | "node";     // 司令塔・控え・ゲーム・ふつう
    kind: "mac" | "linux";
    state: "ready" | "working" | "gaming" | "asleep" | "waking" | "unreachable" | "off";
    since: number | null;          // いまの様子になった時刻（秒）。働いている・空いている機械は、起きた時刻。見ていなければ null（手元はいつも null）
    reason: string;                // 利用者の言葉で 1 文（無ければ空）
    can_wake: boolean;             // 起こせる設定がある
    gpu: { name: string | null; busy: number | null; vram_used_mb: number | null; vram_total_mb: number | null; temp: number | null } | null;
    cpu: number | null; memory: { used_mb: number; total_mb: number } | null;       // ほかの機械は、相手の AONEXIS が /v1/node の system で言った値。代理だけの機械と古い版は null
    models: { id: string; kind: string; runtime: string | null; tps: number | null }[];       // 載っている物だけ。tps は直前の 1 件の速さ（手元のモデルだけ）
    slots: { total: number; busy: number };
    uses: string[];                // いま使っている仕事の名前（その機械の in_use）
    game: string | null;           // state が gaming のとき、代理が言ったゲームの名前（分からなければ null。配信は名前なし）
    seen_at: number | null;        // 最後に答えた時刻（60 秒に丸める。ETag を毎回変えない）
  }[];
  standby: { active: string; standby: string; copied_at: number | null; state: "ok" | "late" | "none" } | null;
}
work: {
  items: {
    id: string;
    kind: "chat" | "team" | "code" | "command" | "tool" | "media" | "workflow" | "terminal" | "lent";
    title: string; status: "running" | "queued" | "waiting" | "done" | "failed";
    machine: string;               // machines.items[].id
    model: string | null; started_at: number | null; finished_at: number | null;
    progress: { done: number | null; total: number | null; text: string } | null;
    branch: { repo: string; name: string; base: string | null; changes: number | null } | null;
    ask: string | null;            // 人を待っている中身の短い文（質問・許可）。待っていなければ null
    to: string;                    // 押すと開く画面
    via: string | null;            // モデルが機械の外（OpenRouter・契約の CLI など）で動くとき、その名前
    parts: { id: string; title: string; status: 同上; machine: string; model: string | null; via: string | null; started_at: number | null; finished_at: number | null;
             branch: 同上; progress: 同上; ask: string | null; to: string }[];   // 分かれた仕事（最大 24 件）
    parts_total: number;
  }[];                             // 動いている物 → 待っている物 → 終わった物（動いている物があれば 3 件・30 分以内、無ければ 6 件・24 時間以内）
  running: number; waiting: number;
}
```

- 毎秒変わる値（GPU の使用率など）は 5 に丸める。手元の細かい値は、今のメトリクスの WebSocket から画面が足す。
- `git` を呼ぶのは動いている作業の作業場所だけ・60 秒使い回し・時間切れ 2 秒・イベントループの外。
- 権限: `machines` は `system.view`、`work` は `workflows.run`（本人の物。だれの物でもない仕事は、今の `_not_jobs` と同じく管理者だけ）。

## 5. 見た目

- 質感は今の AONEXIS（暗い地・細い縁・等幅数字）と同じ家族。機械の 3 枚は、Mac mini・タワー・ゲーム機と分かる線画を持ち、様子で光り方が替わる（働く＝脈打つ・空き＝静かに点る・寝る＝暗く沈む・ゲーム＝別の色）。
- 主役の動きは 1 つ: 司令塔から機械へ、機械から戻る流れ。値が変わった・仕事が生まれた・枝が合流した時だけ動き、何も無い時は止まる。`data-motion="reduce"` と、画面が隠れた時は全部止める。transform と opacity だけを動かす。
- 赤は壊れた時だけ。「0%」「未ロード」「なし」を大きく出さない。
- 説明文を置かない。見出し・値・操作だけで分かる形にする。画面の中に、作り方や仕組みの言葉を出さない。
