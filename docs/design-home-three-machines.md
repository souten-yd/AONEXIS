# ホームの大改修: 3 台の機械・実行中の作業・分岐（設計）

- 日付: 2027-01-02　前の設計: `docs/design-home-redesign.md`（負荷を減らす仕組み・見た目の決まりは引き継ぐ。置き方はこの文書が新しい）
- 依頼（利用者）: 「改めて新しいPc構成になっているので、ホーム画面を適切な機能ごとに分解してワクワクするようなモダンなUI/UXとなるように大改修して。PC/モバイル共に最適化表示として。実行中の作業や分岐状況やPcの状況がわかるようにして。」
- 今のホームの問題: AONEXIS が 1 台で動いていた頃の形で、「この機械の GPU・CPU・RAM」が主役。司令塔の Mac が静かだと「0%」「未ロード」が大きく出るが、ほかの機械で何が動いているか・どれが寝ているか・作業がどこへ分かれたかは、どこにも出ない。

## 1. 開いて 3 秒で分かること（この順）

1. 何か私を待っているか（要対応・質問・承認）
2. 3 台は今どうしているか（動いている・空いている・寝ている・ゲーム中・つながらない）
3. いま何が進んでいて、どの機械へ分かれ、どこまで来たか

## 2. 機能ごとの区画（できた形。`frontend/src/features/home/`）

上から 3 段。PC ではここまでがスクロールなしの 1 画面。

| 段 | 部品 | 中身 | 無いとき |
|---|---|---|---|
| **ひとこと** | `board/Lead.tsx` | 私を待っている事を 1 文で（質問・要対応・つながらない機械・失敗）。何も無ければ「n つの作業が進行中」「静かです」。行き先のボタンは 1 つ。要対応が 2 件以上なら、ボタンで一覧（`AttentionCard`）がその場で開く | 「静かです」と、作業を始める入口 |
| **盤** | `board/Board.tsx`・`Graph.tsx`・`model.ts` | **機械が列を兼ねる 1 枚**。機械ごとの列に、役（司令塔・控え・ゲーム）・様子・GPU と VRAM・載っているモデルと並列。作業 1 件が 1 本の幹、分かれた仕事は枝で、その仕事をしている機械の列へ伸びる。枝の先に名前・モデル・git の枝・進み。質問待ちは印、終わった枝は幹へ戻る。機械を押すとその場で開き、理由・写しの様子・「起こす」（今ある `WakeButton`）・行き先が出る | 仕事の無い機械の列は畳む（名前・様子・1 行）。動いている作業が無ければ、その日に終わった作業（最大 6 件）を灰色の図で出す。1 台だけなら、余った高さにその機械の線（GPU・メモリ・通信）を大きく出す |
| **帯** | `board/Strip.tsx` | AI（載っているモデルと機械・速さ・並列・文脈、外部 AI の実行中、行き先は早見表とモデル）／常駐と Add-on（落ちた物だけ名前で出す）／ニュース 3 件（PC）／この機械の通信・ディスク・電力（1600px〜） | 区画ごと出さない |
| **細かい計器** | 今までのカード（`GpuCard`・`SystemCard`・`FlowCard`・`ActivityCard`・`NextCard`・`NewsCard`） | 温度とファン・CPU と RAM の線・電力と電気代・モデルを降ろす・文脈と速さ・外部 AI の残高と費用・次の予定。盤の下に並ぶ | ふだんは出さない。**この機械を開いた時**（GPU とシステム）か**エキスパート**（全部）で出す。スマホのニュースのカードはいつも出す |

- **作業が 1 つも無い時**（進行中も、その日に終わった物も無い）は、盤の代わりに機械そのものを主役にする（`board/Fleet.tsx`）。機械ごとの枠で、頭（絵 64px・名前・様子）の高さをそろえ、下は値に使う。この機械は GPU・CPU・メモリ・通信を大きい数字と直近 4 分の線で（温度とファンも）。動いているほかの機械は GPU と VRAM を大きい数字と太い帯で、モデル・何に使われているか（`uses`）・起きてからの時間・写しの時刻。切れている機械は枠を狭くし、起こせるなら「起こす」、無ければ機械の設定へ。下に、作業を始める入口（AI に聞く・開発を始める・チームに頼む・資料を探す）。入口は、作業が 3 行以下で下が空く時の PC にも出す。スマホは機械を縦に並べ、線は描かない。
- 作業が 3 行以下の時は、列を畳まず、盤の高さを中身に合わせる（空白を広げない）。
- **電源が切れているだけの機械は警告にしない**（`model.ts` の `downWorry`）。ゲーム用・起こせる機械・ふつうの機械が答えない時は、ひとことは普段どおりで、機械の所に「切れているか、離れています」。警告にするのは、動いている作業がその機械に残っている時、起こせない控え・司令塔が答えない時、写しが遅れている時（`standby.state = late`）だけ。
- 機械が「動いている」のに盤に作業が無い時は、理由（`uses`）を機械の所に必ず出す。
- **読めなかった区画・古い値**（要約の `errors`・`stale`）: 全体は止めず、その場所だけに出す。`work` が読めない時は `jobs` から作り直さず、ひとことも「作業の様子を読めませんでした」（「静かです」と言わない）。`machines` が読めない時は「機械の様子を読めませんでした」で、前の画面の値が手元にあれば古い印を付けて残す。`stale` は値を出したまま、ひとことの下に「機械は 3 分前の値」（`stale_at` が無ければ「少し前の値」）。帯の区画（ニュース・常駐・モデル）は、その区画だけ「読めませんでした」。区画そのものが無い古い本体（`errors` にも無い）は、今までどおりこの機械 1 台と `jobs`。
- 台数: 静かな形は 4 台まで 1 段（5 台からは折り返す）。スマホの板は 5 台から様子を点の形だけにする。
- 列の中の行の順は、線の交わりが少なくなるよう画面側の純粋な関数で決める（`model.ts` の `orderLane`。試験は `model.test.mjs`）。
- 機械の色: 1 台に 1 色（この機械＝青、控え＝紫、ゲーム＝珊瑚、4 台目から落ち着いた別の色）。線・点・機械の絵・使用率の棒に使う。様子（動く・空き・寝る・ゲーム中・つながらない）は、色でなく明るさ・形・言葉で表す。値は `frontend/src/styles/machines.css` の `--m-1..`、どの機械がどの色かは `features/machines/colors.ts` の `machineSlots`、絵は `features/machines/MachineIcon.tsx`（早見表と共用）。
- `via`（機械の外で動くモデル）は、行の機械の名前の所にその名前を出す。`machine` が空（配る先が未定）の仕事は、幹と同じ列に置く。`parts_total` が `parts` より多い時は、幹の行に「ほか n」。
- 古い本体（`machines`・`work` の区画が無い）でも崩れない: この機械 1 台の盤になり、仕事は `jobs` から作る（`board/useBoard.ts`）。

## 3. 置き方

- **PC（1024px から）**: スクロールなしの 1 画面（1280×720〜2560×1440）。時間は左から右（いまが右の端）。横の位置は順番で決め、長く動いた作業が幅を取りすぎない。行の名前は「いま」の線の右。
- **スマホ・タブレット（〜1023px）**: 1 列。最初の 1 画面に、ひとこと・機械の板・作業の先頭が入る。機械は詰めた板を横に並べ（横スクロールにしない）、押すとその場で開く。板から機械の色の線が下へ伸び、枝は縦に描く。縦の線は、その機械を使う最後の行で終わる。320px は、使っている機械の線だけ描く。押す所は 44px。
- 描き直し: 盤の絵は、要約の中身か大きさが変わった時だけ作り直す（2 秒ごとのメトリクスでは、棒と数字だけが変わる）。分の表示は 60 秒ごと。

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
    machine: string;               // machines.items[].id。実際に送った機械の記録が先、無ければいま頼むと行く所（node_router.look）。機械が決まっていなければ空の文字
    model: string | null; started_at: number | null; finished_at: number | null;
    progress: { done: number | null; total: number | null; text: string } | null;
    branch: { repo: string; name: string; base: string | null; changes: number | null; stale?: true } | null;      // stale = 読み直せず、前の値を出している（置き場が返らない・時間切れ）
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
- `git` を呼ぶのは動いている作業の作業場所だけ・60 秒使い回し・時間切れ 2 秒（1 つの場所の全部で 4 秒、要約が待つのは 1 秒）・イベントループの外。利用者の索引（`.git/index`）は書き換えない。
- 固まったディスクで全体を止めない: 区画を待つのは 4 秒まで。間に合わない区画は前の値を出して `stale: string[]` に名前を入れ、前の値が無ければ `errors: string[]` に入れて抜く。前の値の区画から作った区画（アプリ → 要対応、使用中の理由 → 機械）も `stale` に入れる。`stale_at: { [区画名]: 秒 }` は元の値を取った時刻（画面が「◯分前」と出す。一度も読めていない物が元なら、その区画の時刻は無い）。返らない置き場は 5 分読まず、2 本目も出さない。
- 権限: `machines` は `system.view`、`work` は `workflows.run`（本人の物。だれの物でもない仕事は、今の `_not_jobs` と同じく管理者だけ）。

## 5. 見た目

- 質感は今の AONEXIS（暗い地・細い縁・等幅数字）と同じ家族。機械は、Mac mini・タワー・ゲーム機と分かる線画を持つ（寝る＝暗く沈む、つながらない＝破線、ゲーム中＝機械の色の面）。
- 主役の動きは 1 つ: 進んでいる枝を流れる光と、枝の先の脈。何も動いていない時は止まる。`data-motion="reduce"` と、画面が隠れた時（`.hm[data-paused]`）は全部止める。transform と opacity だけを動かす。
- 祝い（粒）は、要対応が 0 になった時と、作業が終わった時。10 秒に 1 回まで（設定で切れる）。
- 赤は壊れた時だけ。「0%」「未ロード」「なし」を大きく出さない。
- 説明文を置かない。見出し・値・操作だけで分かる形にする。画面の中に、作り方や仕組みの言葉を出さない。

## 6. 試験

- `frontend/src/features/home/board/model.test.mjs`（`node --test`）: 列の順・線の交わり・ひとことの優先・機械の外で動く物。
- `frontend/e2e/home-board.spec.ts`: 忙しい・静か・つながらない＋ゲーム中・1 台だけ × 1440・390・320 × 暗い・明るい、機械を開く、エキスパート、要対応の一覧、区画の無い本体、動きが止まること、描き直さないこと、本物の要約（作り物なし）。
- 細かい計器の中身は `frontend/e2e/new-home.spec.ts`、殻と広い画面は `lux-desktop.spec.ts`。
