# PC 版の画面の設計（Lux）

PC（幅 768px〜。主に 1440／1920／2560）の見た目と構成の正本。画面を作る・直す人は、これだけ読めば同じ品質で作れるようにしてある。
土台は 2 つの素の CSS（Tailwind の構文を使わない）。
- `frontend/src/styles/lux.css` — 共通の部分（変数・画面の型・部品・計器）。姉妹アプリの Noesis へは、このファイルを 1 字も変えずに写す。アプリの名前のついた変数に頼らない（使うときは `var(--cd-ram, var(--lx-accent))` のように控えを書く）。
- `frontend/src/styles/lux-aonexis.css` — AONEXIS だけの部分（zinc の染め直し・殻・Ctrl+K）。読み込む順は `lux.css` → `lux-aonexis.css`。

画面ごとの CSS は lux.css より後に読まれることがある（画面は遅れて読み込む）。上書きは並び順に頼らず、画面の根の class を頭に付けた詳細度で決める（例: `.st .st-switch`）。
手本は Home（盤）と Knowledge（机・一覧＋詳細）。型の決まりは `frontend/e2e/lux-desktop.spec.ts` が確かめる。

## 1. 方向 — 墨紺の計器盤

冷たい墨の面に、温かい白の文字。構造は真鍮の細い線、いま・選択・主操作だけが宝石（アクセント）の色を持つ。
1 画面に面を持つ主役は 1 つで、残りは線と余白で分ける。数字は細く大きく、名前は小さく字間を空ける。明るい側は和紙の白。

- 選んだ理由: 色を足さずに面・線・字の強弱だけで上質さを出すので、アクセント 6 色・OLED 黒・ライトのどれでも成り立ち、毎日見ても疲れない。機械を操る道具（計器）の性格にも合う。
- 捨てた方向 1「ガラスと光」（半透明・ぼかし・光るグラデーション）: 閲覧する PC の GPU をローカル LLM と分け合うので、ぼかしと常時の動きが使えない。
- 捨てた方向 2「カードの格子を磨く」（今の黒いカードの角と影を整える）: どの画面も同じ重みのままで、「よくある管理画面」から抜け出せない。
- Noesis は同じ土台で性格だけ変える（知を読む書斎）: 面と線は同じ、読む幅と本文の行間を主役に、数字の代わりに見出しの字を大きくする。

## 2. 土台の変数（`lux.css`。全幅で読めるが、携帯ではいまの zinc の値を指す）

| 種類 | 変数 | 暗い側 | 明るい側 | 使い所 |
|---|---|---|---|---|
| 面 0 | `--lx-bg-0` | 舞台より暗い墨 | `#ebe7de` | 殻（サイドバーの地）だけ |
| 面 1 | `--lx-bg-1` | `#0e1013` | `#f8f6f1` | 舞台（画面の地）。面を持たない区画はここに直接置く |
| 面 2 | `--lx-bg-2` | `#16191d` | `#ffffff` | 盤（主役・まとまった道具・選んだ行） |
| 面 3 | `--lx-bg-3` | `#22262c` | `#f0ede6` | くぼみ・入力・hover |
| 線 | `--lx-line`／`--lx-line-2` | 白 7.5%／14% | 墨 9%／17% | 細い線（区切り）／強い線（入力の枠） |
| 文字 | `--lx-ink`／`-2`／`-3` | `#ecebe6`／`#a5a39b`／`#918f88` | `#1b1a18`／`#54514a`／`#6c685f` | 本文／補足／注記（どれも面 1〜3 の上で 4.5:1 以上） |
| 真鍮 | `--lx-metal` | `#cdb98f` | `#86703f` | 構造だけ: 区画の小さな題・主役の盤の上端の線・空の姿の印 |
| 宝石 | `--lx-accent`／`-ink`／`-soft` | accent 400／300／14% | accent 600／700／11% | いまいる所・選んだ行・主操作・進み具合 |
| 状態 | `--lx-ok`／`--lx-warn`／`--lx-err`（＋`-ink`） | | | 赤は破壊的操作と重大エラーだけ。色だけで伝えず言葉を添える |
| 守り | `--lx-lock` | `#e3b765` | `#a16207` | 守る資料・鍵の印 |
| 角 | `--lx-r-stage` 14／`--lx-r-panel` 14／`--lx-r-ctl` 9／`--lx-r-chip` 999 | | | 舞台／盤／ボタン・入力・行／丸い札 |
| 影 | `--lx-shadow-1`／`--lx-shadow-2` | 上端の内側の光 | 短い落ち影 | 盤／舞台と主役の盤。大きな blur は使わない |
| 文字の段 | `--lx-fs-display` 40〜60／`h1` 22／`h2` 15／`body` 13.5／`small` 12／`micro` 11 | | | 主役の数字（太さ 300）／題／区画の題／本文／補足／注記・小さな題（字間 .16em） |
| 読む幅 | `--lx-read` 44em | | | 本文・会話・設定の説明（およそ 40〜44 字） |
| 余白 | `--lx-pad` 20〜40／`--lx-gap` 16〜28／`--lx-board-max` 1840 | | | 画面の外周／区画のあいだ／盤の最大幅（幅に合わせて clamp） |
| 動き | `--lx-t1` 120／`--lx-t2` 180／`--lx-t3` 260ms・`--lx-ease` | | | hover の返事／開閉／画面に入るとき。transform と opacity だけ |

**zinc の染め直し**: 768px〜 では `--color-zinc-50〜950` を上の面と文字の色へ差し替えている。だから `bg-zinc-900`・`text-zinc-500`・`border-zinc-800` で書かれた今の画面も、
書き換えずに同じ調子になる（OLED 黒は詳細度で勝つのでそのまま効く）。新しく書く所も Tailwind の zinc と accent でよい。`lx-*` は「型と強弱」を付けるときに使う。

## 3. 殻（`layouts/AppLayout.tsx`）

- **舞台**（`.lx-stage`）: 画面の中身は、殻の上に置いた 1 枚の板（余白 8px・角 14px・細い線）。全画面の拡張機能のときだけ板を外す（`data-fullscreen`）。
- **サイドバー**（`.lx-rail`・幅 248px／畳むと 64px）: 「よく使う」は大きく明るい行（38px）、残りのまとまりは小さく静かな行（32px）。まとまりの名前を押すと畳める
  （端末に覚える `cd-nav-folded`。畳んでも、いまいる所の行だけは残る）。いまいる所は、面 2 の行と左端の宝石の棒。ピン留め・隠す・並べ替えは設定 → 表示のまま。
- **機械の脈**（`[data-rail-pulse]`）: サイドバーの下に GPU の使用率・温度・電力を 1 行で。どの画面にいても機械の今が分かり、押すと System へ行く。新しい取得はしない。
- **題名の帯**: 題名（h1・18px／28px。試験が確かめている）は `PageHeader` で渡す。右に主操作 1 個＋メニュー・エキスパート・承認待ち。画面の中に同じ題名をもう一度書かない。
- 画面内の入口の切り替え（タブ）は、題名の帯のすぐ下の細い帯に左寄せで置く（`SegmentedTabs` に `lx-seg` と `w-fit` を付ける）。中央に浮かせない。

## 4. 型（どの画面も、4 つのどれかに当てはめる）

### 4.1 盤 — Home・System・Diagnostics・設定の入口
主役の盤が 1 枚（`.lx-panel[data-hero]`）。ほかは面を持たない区画（`.lx-section`）を 12 列の格子に並べる。最大幅は `--lx-board-max`。2000px〜 は中央寄せで止めず、その画面の CSS で幅を 2440px まで広げて列を増やす（6 章）。

```tsx
<div className="lx-board">
  <section className="lx-panel lx-enter" data-hero="">…いちばん大事な今の様子（数字は .lx-stat）…</section>
  <section className="lx-section lx-span-6"><div className="lx-section-h"><h2>ニュース</h2><Link className="lx-section-x lx-more" to="/news">開く</Link></div>…</section>
  <section className="lx-section lx-span-3">…</section>
  <section className="lx-section lx-span-3">…</section>
</div>
```
手本: `features/home/`（`home.css` の「PC の盤」）。機械の今（GPU の輪とシステム）を 1 枚にまとめ、下に ニュース 6・動いているもの 3・次の一手 3。
要対応があるときは、次の一手の列を要対応へ譲る（要対応の印は常に出す）。1 画面に収め、スクロールさせない（一覧は高さに入る件数だけ出す `useFitCount`）。

ほかの手本（どれも PC は 1100px〜。それより狭い幅は前の縦の並び）:
- **System**（`features/system/SystemBoard.tsx`）: 主役は「機械の今」。CPU・GPU・メモリ・電力を弧の計器（`Gauge`）で横に並べ、下に事実 3 行・線・内訳。区画は ディスク 7・ネットワーク 5・プロセス 7・自己診断 5。
- **Diagnostics**（`features/diagnostics/DiagnosticsBoard.tsx`）: 主役は 自己診断（注意と異常だけを大きく・正常は数にして畳む）と、再起動の時間の帯。記録の無い区画は 1 行（`.dg-quiet`。題は残す）。**正常を並べて注意を埋もれさせない。**
- **Models**（`features/models/models.css`）: 主役は「いま載っている」。下に棚（札の格子 `repeat(auto-fill, minmax(340px, 1fr))`）、脇に「いまの様子」。行の操作は主操作 1 個＋メニューのまま（棚の「ロード」の文字は、行に触れたときだけ）。

### 4.2 一覧＋詳細 — Knowledge・Patent・Files・GitHub・Apps
幅 1360px〜 で 2 列（`.lx-split`）。左が一覧（幅 380〜560px）、右が詳細。列ごとにスクロールする。**右を空にしない**: 選んでいないときは「まとめ」を出す。
選んだ物は URL に持ち（`?doc=`）、一覧は残したまま右に開く。選んだ行は `aria-current="true"` と左の宝石の棒。Esc で詳細を閉じる。1360px 未満は前の 1 列（一覧 → 詳細に替わる）。

```tsx
const split = useMediaQuery("(min-width: 1360px)");
return split ? (
  <div className="flex h-full min-h-0 flex-col">
    <div className="shrink-0 border-b border-zinc-200/70 px-[var(--lx-pad)] py-2.5 dark:border-white/[0.07]">{tabs}</div>
    <div className="lx-split flex-1">
      <div className="lx-split-list">{list /* currentRef を渡して行に印 */}</div>
      <div className="lx-split-detail">{selected ? detail : <Overview />}</div>
    </div>
  </div>
) : (selected ? detail : list);
```
一覧の行の列は、画面の幅（`md:`）ではなく入れ物の幅（`@container` と `@2xl:`）で決める。狭い左の列では自動で 1 行ずつの姿になる（手本: `features/knowledge/library/Library.tsx`）。
「まとめ」の手本は `features/knowledge/KnowledgeOverview.tsx`（件数の大きな数字・種類ごとの内訳の棒・守りの決まり・新しく入った物・次の一手）。

### 4.3 作業の机 — Assistant・Workflows・News の読む画面・Knowledge の「探す」
中央は読む幅（`--lx-read`。探す・入力の列は 49rem まで）を保ち、1280px〜 で脇に文脈の列（280〜380px・左に細い線）。脇の列は面を持たない。

```tsx
<div className="lx-desk" data-side="">
  <div className="lx-desk-main">…読む・書く・探す…</div>
  <aside className="lx-desk-side" aria-label="書庫の今">…文脈（件数・関連・次の一手）…</aside>
</div>
```
脇へ移した物は、中央から消す（同じ入口を 2 か所に出さない。例: 「探す」の件数の入口は `min-[1360px]:hidden`）。

### 4.4 設定 — `pages/Settings.tsx`・`features/settings/settings.css`

1100px〜 の姿（携帯と 768〜1099px の並びは前のまま。部品の見た目だけ 768px〜）。

- **入口（分類を選んでいない `/settings`）は盤「今の様子」**（`SettingsOverview.tsx`）。要対応があればそれが主役（押すとその面へ）、無ければ「順調」。下に AI・次の予定・更新のいまの値と行き先。ここは見るだけで、値を変える部品は置かない。取得は各面と同じ読み取りの使い回しで、権限の無い物は読まない。
- **分類を開いたら 左＝分類・中＝設定・右＝この面の目次**。枠の幅は面が変わっても同じ（左の分類が動かない）。中の設定は 62rem で止める（「名前は左端・スイッチは右端」にしない）。表・図のある面（入り切り・オプション機能・ファン）だけ 76rem。
- **目次**（`FaceToc.tsx`・1500px〜）は、描かれたカードの題（h3）から作る。見ている所に印。目次で選んだ枠は、自分で画面を送るまで印を保つ。
- **面の切り替え**は題の下に `.lx-seg`（リンクのときは `aria-current="page"` の駒が浮く）。
- **部品**: スイッチは「色＋つまみの位置＋印（入は｜、切は○）」。横の選択肢は溝と駒で、選んだ駒に ✓。選ぶ欄は右に山形。保存の帯（`.st-savebar`）は下書きがあるときだけ・ぼかさない。class は `features/settings/primitives.tsx` の部品に付けてある（`st-card`・`st-switch`・`st-select`・`st-input`・`st-choice`）。新しい設定は部品を使えば同じ姿になる。
- **入り切り**（1360px〜）は表: 1 つの作業＝1 行で、入切・自動の作業とモデル（いまの値）・動かす機械が横に並ぶ。細かい物（自動の作業の入切・モデル）は行を開いて出す。値を変える部品は縦の並びと同じ物（`UsageRows.tsx` の `UsageItem` の `table`）。
- **1 日の帯**（`ScheduleSettings.tsx` の `DayChart`）: 夜と昼の地・止まる時間は斜線の帯・始まる時刻は印・いまの時刻は縦の線（開いたときの位置のまま）。名前は行ごとに左へ置く（重なっても読める）。図は `aria-hidden` で、読み上げには文を渡す。

## 5. 部品（`lux.css`）

| 部品 | 書き方 | 決まり |
|---|---|---|
| 盤 | `.lx-panel`（主役は `data-hero`） | 面を持つのは主役と、まとまった道具だけ。盤の中に盤を入れない |
| 区画 | `.lx-section` ＋ `.lx-section-h > h2`（右の行き先は `.lx-section-x`） | 面なし。題は真鍮の小さな字、右へ細い線が伸びる |
| 小さな題 | `.lx-eyebrow` | 11px・字間 .16em・真鍮。1 つのまとまりに 1 つ |
| 数字 | `.lx-stat > .k`（名前）`.v`（値。単位は `<small>`）`.s`（補足）。大きくは `data-size="lg"` | tabular-nums。主役の数字は太さ 300。1 画面に `lg` は 1〜2 個 |
| 札 | `.lx-tag`（`data-tone="accent｜ok｜warn｜err｜lock｜metal"`） | 色だけで伝えない。守る資料は `lock`、出どころ（Noesis など）は `metal` |
| 空の姿 | `.lx-empty`（中央は `data-center`）＞ `-mark`・`-t`・`-d`・`-acts`・`ul.lx-empty-can` | 破線の箱にしない。題 → 何が出るか → 次の一手（主操作 1 個）→ ここでできること |
| ボタン | `.lx-btn`（主操作 `data-primary`・静かな操作 `data-quiet`） | PC は高さ 36px。主操作は 1 画面に 1 つ。赤は破壊的操作だけ |
| 一覧の行 | `.lx-row`（選択は `aria-current="true"`） | 面 2＋左の宝石の棒。hover は墨 5% |
| 名前と値 | `dl.lx-dl` | 詳細の脇・まとめ |
| 内訳の棒 | `.lx-bar > i`（`--p` に 0〜1） | 伸びは scaleX。常時は動かさない |
| 切り替え | `SegmentedTabs` に `className="lx-seg"` | くぼんだ溝に浮いた駒。帯の左に置く |
| キー | `kbd.lx-kbd` | 近道の案内（Ctrl K・Esc） |
| 弧の計器 | `<Gauge value label tone inner>`（`components/lux/Gauge.tsx`・`.lx-gauge`） | 0〜100 の割合だけ。90 以上は注意の色。内側の細い弧は 2 つ目の割合（VRAM など） |
| 細い線 | `<Trace values max label tone>`（`.lx-trace`） | 静止の線。割合でない値は `niceMax()` で上端を決める。必ず `label`（読み上げ） |
| コアの棒・内訳 | `<Cores>`（`.lx-cores`）・`.lx-parts > i`（`--w` と `data-tone`）・凡例 `.lx-key` | 色だけにせず、凡例に名前と値を書く |
| 入るとき | `.lx-enter`（順に出すなら `style={{ "--i": n }}`） | 260ms・1 回だけ。設定「画面の動き: 控えめ」では出ない |

空の姿の例:
```tsx
<div className="lx-empty">
  <span className="lx-empty-mark"><IconChip /></span>
  <p className="lx-empty-t">まだモデルがありません</p>
  <p className="lx-empty-d">棚から選ぶと、会話・調査・要約がこの PC だけで動きます。</p>
  <div className="lx-empty-acts"><button className="lx-btn" data-primary="">モデルを登録</button></div>
  <ul className="lx-empty-can"><li>呼ばれたときに自動で載ります</li><li>用途ごとに別のモデルを選べます</li></ul>
</div>
```

## 6. 幅ごとの決まり

| 幅 | 決まり |
|---|---|
| 〜767px（携帯） | **変えない。** zinc の染め直し・殻・型はどれも効かない。新しい部品を携帯にも出すなら、`--lx-*` が前の値を指すことを写真で確かめる |
| 768〜1279px | 染め直しと殻だけ。画面は前の 1 列（盤は 2 列で縦に流す） |
| 1280〜1359px | 作業の机の脇の列が出てよい。一覧＋詳細はまだ 1 列（E2E の PC 幅 1280 は前の並びのまま） |
| 1360〜1919px（1440） | 一覧＋詳細は 2 列。盤は 12 列。窮屈にしない（脇の値は折り返してよいが、切らない） |
| 1700px〜（1920） | 余白と数字が clamp で広がる。空きは計器で埋める: Home は主役の盤の下に「流れ」の帯（GPU・電力・通信・ディスクのここ数分）。区画は 3 列にしてよい |
| 2000px〜（2560） | **中央寄せで止めない。** 画面ごとに幅を 2440px まで広げ、構成を変える: Home は盤の右にニュースの列・下の段に流れ（大きな線とコア）、System は下の段を 3 列、Models は棚を 4 列以上。新しい取得は足さず、手元にある値（メトリクスの点・要約）で埋める |

高さは 720px から。1280×720 でスクロールなしに収まる盤は、`vh` の clamp で数字と余白を縮める（`home.css` を参照）。

### 楽しさの決まり
待っている間は止まっている・1 回だけ動く、の範囲で入れる。いま入っている物: 時間帯で Home の主役の盤の地の階調とひとことが変わる（`data-daypart`・静止）／開いたとき目盛りが現れ、最初の値で輪が満ちる／Ctrl+K は板が降り、選んだ行の印が行から行へ滑る（`.lx-pal-glide`）／ボタンと行は押すと少し沈む。祝い（`home/celebrate.ts`）と重ねない。設定「画面の動き: 控えめ」では出さない。

## 7. してはいけない事

- `backdrop-filter`・大きな `filter: blur`・待っている間も回り続ける動き（脈・回転・光の流れ）。動きは仕事が進んでいる間と、操作への返事だけ。
- どの区画にも面と枠を付ける（黒いカードを並べる）。主役以外は `.lx-section`。影を 3 段以上重ねる。盤の中に盤。
- 真鍮を状態やボタンに使う・宝石（アクセント）を飾りに使う。真鍮＝構造、宝石＝いま・選択・主操作。色を直に書く（`#3b82f6` など）。
- 右の列を「選んでください」だけで空ける。破線の箱だけの空の姿。全操作のボタンを並べる（主操作 1 個＋メニュー。細かい物はエキスパート）。
- 中身を `max-w-3xl` で中央に 1 列だけ置いて両脇を空ける。型（盤・一覧＋詳細・机）のどれかに当てはめ、読む幅は中の列で守る。
- 携帯の見た目・`data-testid`・URL・要対応の印・守る資料と鍵の表示・確認の表示を、見た目の都合で減らす。
- 外部のフォント・CDN・新しい npm パッケージ。PC でしか使わない重い部品を最初に読む JS へ入れる（`lazy` で分ける）。

## 8. 作るときの手順

1. 型を決める（4 章）。主役を 1 つ決め、ほかを区画へ落とす。空の姿と、いっぱいの姿の両方を書く。
2. 作る → 撮る（1440／1920／2560 × ダーク／ライト × エキスパートの切と入・サイドバーを畳んだ姿・390px）→ 自分で見て直す。
3. `e2e/lux-desktop.spec.ts`（殻・Home・Knowledge）か `e2e/lux-boards.spec.ts`（盤の画面）に、その画面の型の決まり（スクロールなし・右が空でない・印が残る）を 1 本足す。`npm run build` の大きさを前と比べる。
