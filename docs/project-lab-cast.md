# Project Lab「声と立ち絵」（キャストの見直し）

プロジェクトごとに、登場人物の声（SonicForge・Irodori）と立ち絵（MediaForge）を、画面のボタンだけで「作る → 選ぶ → 試す → 採用／別の候補／作り直す」まで回す。
画面: `/project-lab/<project>/cast`（人物は `/project-lab/<project>/cast/<人物 id>`）。Project Lab の見出しの下の「声と立ち絵」の帯（人物が 1 人以上のとき）から開く。人物がまだいないプロジェクトは、プロジェクト情報の「声と立ち絵を始める」と「…」メニューから。
実装: `backend/app/project_lab/cast_store.py`（保存）・`cast_flow.py`（状態と作業列）・`cast_exec.py`（外の担い手への口）・`cast_router.py`（API）、`frontend/src/features/projectlab/cast/`。

## 使い方（2026-12-09 に画面を作り直した）

設計: `~/ControlDeck-評価/2026-12-09-声と立ち絵-UX見直し/design.md`。画面の部品: `frontend/src/features/projectlab/cast/`（`castState.ts` が状態→見せ方の 1 か所。カード・絞り込み・並び・段・大きなボタン・帯が同じ関数を使う）。

1. **入口**: Project Lab の見出しの下に帯（人数・確認待ち・台詞が古い・要確認の台詞・作業中）。SonicForge が使えないときは帯に「SonicForge なし」の印。パンくず「Project Lab › （プロジェクト名） › 声と立ち絵」で、プロジェクトを選んだ Project Lab へ戻れ、帯からまた入れる。
2. **一覧**: 大きなボタン 1 本（対象は画面が決める。`GET …/cast/summary` の `lines.todo`＝声を変えたのに台詞が前の声のままの人・台詞がまだ無い人・途中で止まった人。初回は「全員の台詞を作る」）→ 確認の 1 枚（人数・行数・時間・名前）→「作り始める」（`bulk` `{action:"todo"}`）。絞り込みは 全員／対応が要る／完了（URL の `?f=`）。20 人を超えると名前で探せる。カードの ▶ で今の声を 1 回で聞く。
3. **人物**: 段の表示（声: 聞く → 直す → 選ぶ → 試す → 採用。立ち絵: 見る → 直す → 選ぶ → 採用）と、画面の下に貼り付く主ボタン 1 つ。下書きは欄を離れたとき・画面を離れたときに自動で保存。立ち絵は案をタップで選び、主ボタンで採用（1 段）。確認待ちの人は「次の人へ」で対応が要る人へ進む。聞く部品は ▶ のボタン 1 つで、共有の再生器（別の ▶ を押すと前は止まる）。
4. **声を採用しても、台詞は既定では作らない**。1 人ずつ直す間に次の人の候補作りを待たせないため。まとめては一覧の大きなボタン、その人だけは人物の画面の「この人の台詞だけ今すぐ作る」。「その他 › 採用したら台詞も作る」（`settings.json` の `auto_lines_after_adopt`・既定 false）で従来の自動に戻せる。
5. **SonicForge・MediaForge が使えないとき**: `summary.addons`（判定は `cast_exec.availability`）で、声の段のボタンを出さず「声を作るには SonicForge が要ります（設定の機能から入れる）」を出す。立ち絵は MediaForge。作業列へ積む前に断るのは backend（MCP の道具と同じ）。
6. 「その他」: 人物の取り込み・新しい人物・声の取り込み・声のプリセット・要確認の行だけ読み直す・全員の台詞を作り直す・ASR・手元の LLM のモデル・採用したら台詞も作る・Irodori の注意・作業の列・エキスパート。
7. 作業は 1 本の列で順に回る（GPU は 1 枚）。再起動で途中だった作業は「失敗・もう一度」、待っていた作業は再開する。立ち絵の採用は `adopted/` に置くだけで、ゲームの素材の差し替えはしない。

## 手元の LLM・VLM（クラウドの LLM や Claude には頼らない）

| 段 | 担い手 | 戻り先 |
|---|---|---|
| メモ・正解の性別年齢から声の説明文を書き直す | 手元の LLM（ゲートウェイ text.generate・local_only） | LLM が無い・失敗・日本語でない → 規則（先頭の歳・性別を直し、注文を末尾に足す） |
| 立ち絵の指示文（英文。image.edit は今の絵を参照、image.generate は設定から） | 手元の LLM | 規則の文 |
| 新しい人物: 選んだ画像＋設定 → 声の説明文と ref_text | 手元の VLM（`knowledge/pdf_ingest.vlm_ask` の 1 口・local_only） | 失敗は画面に出して「作り直す」 |
| 候補の推しの印 | 判定の数値（違反の少ない順 → 誤り率 → 長さ）。LLM の判断にしない | — |

- 作った文は画面で見せて直せる。どの方法（LLM／規則／自分で直した）で作ったかと使ったモデル名は `state.json` に残る。
- モデルは「手元の LLM のモデル」（`.controldeck/cast/settings.json` の `llm_model`）で選べる。空ならゲートウェイが選んだ手元のモデル。止まっていれば呼んだときにゲートウェイが載せる（既存の決まり）。
- 宛先は `require_local_target` を通らなければ断る。クラウド・OpenRouter・RunPod へは出ない（ルートマップ `project-lab-cast-llm`）。

## データの置き場（プロジェクトの中だけ）

```
<プロジェクト>/.controldeck/cast/
  cast.json            人物の台帳
  state.json           人物ごとの状態（status は flow から導く。request・flow・result・current・history）
  settings.json        手元の LLM のモデル
  rounds/<id>/voice-N/ 声の候補（cand-K.*）と試作の台詞（trial-*）
  rounds/<id>/image-N/ 立ち絵の案（cand-K.*）
  presets/<id>.json    声のプリセットの正本（1 人 1 ファイル。いまの版と previous）
  presets/index.json   全員の要約（id・name・voice_name・version・at）
  adopted/<id>/        いまの版の声（voice.json は互換のため書き続ける・voice-sample.*・lines/）と立ち絵（image.*）
  adopted/<id>/v<N>/   前の版の音・voice.json・lines/・lines-report.json（再採用の前に移す）
  adopted/<id>/lines/<台詞 id>.wav と lines-report.json   全台詞の作り直しの結果
```

パスは必ず `resolve` した後にプロジェクトの中か確かめる（`..`・絶対パス・symlink の脱出は断る）。別のプロジェクトとは混ざらない。

### cast.json（手で書いても、前の段の出力でも同じ形）

```json
{
  "version": 1,
  "characters": [
    {
      "id": "p1",                      // 必須。英数字・_ . -（64 字まで）
      "name": "架空の司令官",
      "group": "第一班", "role": "司令官",
      "profile": "設定の文", "personality": "冷静", "look": "短い黒髪", "speech_style": "短く言い切る",
      "gender": "男",                  // 男 | 女 | 中性（正解。省略可）
      "age": 43,                       // 1〜120（正解。省略可）
      "image": "art/p1.png",           // 立ち絵（プロジェクト相対）
      "voice_audio": "art/p1-ref.wav", // 今の声の見本（任意）
      "caption": "43歳の男性。低くかすれた声で…",   // 声の説明文。日本語の自然文。先頭に歳と性別
      "ref_text": "灰の傭兵団の代表だ。受け入れろとは言わない。", // 見本として読ませる 15〜40 字の台詞
      "lines": "art/p1-lines.json",    // 台詞の一覧（下）
      "source": {"by": "manual"}       // 出どころ（下）
    }
  ]
}
```
トップが人物の配列だけでも読める。人物は 200 人まで。未知の項目は無視する。

### 台詞の一覧（lines の JSON）

文字列の配列、または次の形の配列（2MB・2000 行まで読む。試作は先頭から 4 行を選ぶだけ・画面の一覧に載せるのは 20 行、全台詞の作り直しは全部を使う）。
```json
[
  {"id": "l1", "speaker": "p1", "text": "分かってる。", "kind": "line", "audio": "art/p1-l1.wav", "source": {"by": "llm", "model": "local-llm"}},
  {"id": "l2", "speaker": "p1", "text": "〈ここは危ない〉", "kind": "monologue"}
]
```
- `id`: 台詞の ID（省略時は `l<番号>`）。`speaker`: 話者の人物 id。`kind`: `line`（通常）／`monologue`（独白）／`cry`（鳴き声）。
- `monologue`・`cry`、および〈〉で囲んだ行・記号の多い行は、声の試作の台詞から外す（外した行と理由は画面に出す）。
- `audio`: 今の声で読んだ見本（任意）。
- `asr`: 今の音の評価（任意）。`{"status": "ok"|"rejected"|"unchecked", "cer": 0.05, "heard": "聞こえた文", "misread": ["閉鎖→平和"]}`。取り込み時に lines-report（版 0）の行へ直す（ok→ok、rejected→review、unchecked→pending）。

### 出どころ（source）
人物・台詞とも `{"by": "manual" | "import" | "llm", "model": "…", "at": "…", "note": "…"}`。手入力は manual、取り込みは import、生成は llm（model 名つき）。取り込み口は省略時 manual として扱う。

### state.json の要点
- `request`: `{rid, at, fix, gender, age, note, image_prompt, locked}`。受付（submit）で `locked` になり固定。
- `flow.voice`: `stage`（idle→design→select→trial→adopted）・`job`（queued|running）・`error`・`round`・`notes`（足した注文）・`candidates`（file・seed・cer・f0・violations・star）・`recommended`・`trial`（lines・excluded・variant）・`caption_used`/`caption_by`。
- `flow.image`: `stage`（idle→generate→select→picked→adopted）・`candidates`（4 案）・`prompt`/`prompt_by`・`mode`（edit|generate）。
- `flow.describe`（新しい人物だけ）: `stage`（describe→ready→done）・`caption`・`ref_text`・`by`。
- `current`: 採用で基準になった物（image・voice）。`history`: 日時つきの記録（request・adopt・accept・cancel・error ほか）。

## 声のプリセット（正本）

- 採用すると `presets/<id>.json` を書く: `voice_name`・`voice_id`・`caption`・`ref_text`・`seed`・`round`・`candidate`・`gender`・`age`・`readings`・`sample`（プロジェクト相対）・`lines`・`caption_source`（by・model）・`engine`（SonicForge の結果に engine・model・revision があれば）・`at`・`version`（採用の回数）・`previous`（前の版の同じ形）。
- 再採用（取り消して出し直した採用）は、前の版の音と JSON を `adopted/<id>/v<N>/` へ移してから新しい版を書く。前の版の声の実体（SonicForge の voice）は、新しい見本で作り直すため消す（同名の別の声は消さず止める）。記録（history）に版が残る。
- presets が無く `adopted/<id>/voice.json` がある人物は、一覧を読み込んだときに presets を作る（版 1・`imported: true`）。
- 画面: 一覧の「声のプリセット（N 人）」（畳んである）。開いたときだけ `sonic.voice.list` で SonicForge の有無を確かめ、無い人に「SonicForge に登録し直す」を出す。人物の画面の「今の声」に版と「前の版」（畳む・聴ける）。
- 登録し直し（`POST …/people/{id}/voice/reregister`・作業列）: 保管した `voice-sample.*` を読み取り grant で渡し、`sonic.voice.create`（method clone・engine tts.irodori・reference_text・rights_confirmed）で同じ voice_name の声を作り、新しい `voice_id` を presets と voice.json に書く。同名の別の声があれば消さず失敗にする。
  - 選んだ理由: `sonic.voice.cast` の preset 段は SonicForge 側の asset_id（期限で消える）が要るが、保管した音は手元のファイルで、clone なら要らない。SonicForge の voicecast ツール自身の登録も「選んだ見本の clone」で、同じ作りの声になる。

## 全台詞の作り直し

- 採用の後の自動の積みは、設定 `auto_lines_after_adopt` が true のときだけ（既定は積まない）。人物の画面の「全台詞」の節のボタンでも積める（「全台詞を作り直す（人を選ばなければ、声を採用し直したのに台詞が前の声のままの人だけ。全員は「全員を選ぶ」で選んだときだけ）」）。順番待ちなら「取り消す」で外せる。動いていれば、いまの 20 行を終えたところで止まり、ここまでの結果は残る。GPU は 1 本の列のまま。
- SonicForge `sonic.voice.cast` の stage synth は 1 回 20 行までなので、20 行ずつ回す（進み具合「台詞 40/120」を作業列と一覧のカードに出す）。
- 判定は synth が返す ASR の関門（誤り率・付け足しの比・長さ）。通らなかった行は句読点だけ変えて読み直す（`punctuation_variant`。最初 + 2 回、合計 3 回まで）。それでも落ちた行（と ASR で確かめられなかった行）は「要確認」で残す。`kind` が monologue・cry の行と〈〉・記号の多い行は読ませず「外した行」として数える。
- **「これでよい」**: 要確認と音のある読み飛ばしの行は、人物の画面の台詞の節で ▶ で聞いて「これでよい」で合格にできる（人が OK の印と「取り消す」つき）。元の判定は `accepted.prev_status`・`prev_reason` に残る。読み直せば新しい判定で置き換わる。
- 保存: `adopted/<id>/lines/<台詞 id>.wav`（id はファイル名に使える形へ直す。試作の `line-N.wav` と混ざらない）と `adopted/<id>/lines-report.json`（`rows[]`: id・stem・text・kind・status（ok／review／skipped）・cer・added_ratio・spoken_sec・attempts・reason・file）。20 行ごとに書くので途中でも残る。要約は presets の `lines_report` にも入る。再採用では前の版の `lines/` と報告が `v<N>/` へ移る。
- 1 行だけの読み直し（読みの辞書つき）は `POST …/lines/rebuild` の `{only:[台詞 id], readings:[辞書名]}`。前の試行の続きの句読点で読む。
- ゲームの素材への書き出しはしない（別の段）。

## 全員の台詞（一覧・取り込み・まとめての操作）

実装: `backend/app/project_lab/cast_bulk.py`、画面は一覧の大きなボタン（`CastLinesButton.tsx`）と「その他」（`CastOther.tsx`）。

- **今の声の取り込み（版 0）**: 採用した声が無い人物に、SonicForge の声を名前 `<接頭辞><人物 id>`（接頭辞は画面で入れ、`settings.json` の `voice_prefix` に残る）で探し、presets へ `version: 0`・`imported_voice: true` で登録する。`voice_id` と名前だけ記録し、声は作り直さない。見本は人物の `voice_audio`（元の素材。動かさない）。同名が複数ある人は選ばず「同名が複数」で返す。採用すると版 1 になり、版 0 は `previous` に残る。
- **評価の取り込み**: 取り込みと同時に、台詞の `asr` と `audio` から `adopted/<id>/lines-report.json`（`version: 0`・`imported: true`・`complete: true`）を作る。行は通常の報告と同じ形（`file` は元の音のパス、`heard`・`misread` が付く）。報告が既にあれば触らない。
- **一覧**: 人ごとの ok・review・skipped・pending・total、声の版、作業の進み、合計（人数・要確認のある人数ほか）。要確認の多い順。
- **まとめての操作**（`POST …/lines/bulk/plan` で見積り → `POST …/lines/bulk`）: `review`（要確認の行だけ読み直す）・`rebuild`（全台詞を作り直す・各人の presets の今の版の声）・`asr`（今の音を `sonic.transcribe` で聞き取り直す。synth は呼ばない）。人ごとに作業列へ積み、見積りは「人数・行数・1 行 5 秒の概算」と対象外の人（理由つき）。取り消しは順番待ちを外し、動いている人は今の 20 行を終えたところで止まる。
- ASR の合否は AONEXIS 側で、聞き取りと台詞を正規化（NFKC・記号除去）して比べ、文字の誤り率 0.15 以下かつ聞こえた文字数が台詞の 1.12 倍以下で ok。誤読の箇所は「正→聞」で残す。

## API（`/api/v1/project-lab/projects/{project}/cast/…`）

権限: 閲覧は `project_lab.view`、変更・作業の依頼は `project_lab.run` と `workflows.run` の両方。変更は監査（人物 ID と操作名だけ。本文は残さない）。

| メソッド・パス | 内容 |
|---|---|
| GET `` | 人物一覧・件数・確認待ち件数・作業列・GPU の空き |
| GET `/people/{id}` | 人物 1 人の詳しい状態 |
| GET `/file?path=` | プロジェクト内の画像・音声を返す（媒体の拡張子だけ） |
| POST `/import` | `{path}` プロジェクト内の JSON を取り込む |
| POST `/people` | 新しい人物を足す |
| PUT `/people/{id}` | caption・ref_text・設定を直す |
| PUT `/people/{id}/request`・POST `/submit`・`/cancel`・`/retry` | 下書き保存・受付（固定）・取り消し・失敗のやり直し |
| POST `/people/{id}/voice/pick｜star｜other｜redo｜adopt｜retrial`・PUT `/voice/caption｜readings` | 声の操作 |
| POST `/people/{id}/image/pick｜star｜other｜redo｜adopt`・PUT `/image/prompt` | 立ち絵の操作 |
| PUT `/people/{id}/describe`・POST `/describe/redo｜confirm` | 新しい人物の説明文 |
| GET `/presets/sonic-status` | 各プリセットの声が SonicForge に今あるか（present・missing・name_conflict） |
| GET `/people/{id}/lines` | 全台詞の報告（行ごとの判定・ファイル）と要約 |
| POST `/people/{id}/lines/rebuild`・`/lines/cancel` | 全台詞（または `only` の行）の読み直しを列へ／取り消す |
| POST `/people/{id}/lines/{stem}/accept`・`/accept/undo` | 要確認・読み飛ばし（音のある行）を人が聞いて「これでよい」にする／取り消す。行を status ok にし `accepted: {by, at, prev_status, prev_reason}` を残す（元の判定は消さない）。音の無い行・作業中は断る。数（合格・要確認）は `report_counts` が status から数えるので、人物・一覧・summary・MCP が同じ数になる |
| POST `/people/{id}/voice/reregister` | 保管した見本の音から声を登録し直す（作業列） |
| GET `/summary` | 軽い要約（帯・大きなボタン用。読むだけ・130 人で約 17 ms・0.5 KB。`addons`・`lines.todo`・`lines.running` ほか） |
| GET `/lines/overview` | 全員の台詞の一覧と合計 |
| POST `/lines/bulk/plan`・`/lines/bulk`・`/lines/bulk/cancel` | `{action: todo｜review｜rebuild｜asr, ids?: [人物 id]}`（`todo` は人を選べない＝ids があれば 422。`plan` の `people[].why` は stale｜missing｜incomplete、`first_time` つき）。見積り／作業列へ積む／全員分を取り消す |
| POST `/voices/import` | `{ids?, prefix?}` SonicForge の既存の声を版 0 として登録（評価も取り込む） |
| GET/PUT `/settings` | 手元の LLM のモデル・`voice_prefix`・`auto_lines_after_adopt` |

## Irodori を使うときの注意

声のモデル Irodori-TTS は次の性質がある（根拠: SonicForge の `docs/voicecast.md` 4・5 章、`docs/19-hq-audio-models.md` 1.1・2 章）。画面にも同じ注意を出す。

1. **日本語専用**。声の説明文・読む文・台詞は日本語の自然文。英語の説明文（Qwen3 の英文 description）は渡さない。日本語でない入力は画面で注意し、LLM が書いた説明文が日本語でなければ規則へ戻す。
2. **読む文（ref_text）は 15〜40 字の台詞**。短すぎ・長すぎると候補の長さが 4〜10 秒に入らない。画面で字数を注意する。
3. **同じ文・同じ声・同じ seed は毎回同じ音**。候補の作り直しは seed を回ごとに変える。台詞の再試行は言葉を変えず句読点だけ変える。clone（参照の声で読む）は要求の seed でなく声の seed を使うので、試作の作り直しは句読点を変えて行う（画面の「句読点を変えて読み直す」）。
4. **〈〉で囲んだ独白・鳴き声・記号の多い行は止まらずに喋りやすい**。試す台詞から外し、外したことを表示する。数字・固有名詞は誤りやすいので、SonicForge の読みの辞書（readings）の名前を画面から指定して synth へ渡せる。
5. **判定は SonicForge の関門の結果をそのまま見せる**（誤り率・付け足しの比 1.12・短すぎ／長すぎ・F0 の性別検査）。F0 は「説明文の性別を外した声を落とす」ための検査で、声の高さの評価ではない。rejected が続くときは「読みを直す」「句読点を変えて読み直す」を出す。
6. **説明文の性別・年齢を外すことがある**。候補が全部落ちたら、「説明文の先頭に歳と性別をはっきり書く」案内と作り直しのボタンを出す。
7. **1 本ずつ・GPU 1 枚**。作業列は直列で、Irodori と画像生成（MediaForge）は同時に回さない。
8. **透かし（SilentCipher）は入らない**。上流はなりすましなどの悪用を禁止している。**実在の人の声を参照に使わない**（参照音声を取り込む所に表示する）。

## 前の段（ストーリー概略 → 人物の設定 → 台詞）をつなぐ口の案

前の 2 段は画面ではなく agent（AONEXIS の OpenCode など）が行う想定。つなぎ口は 2 つ。
1. **ファイルを置けば読む**（今回の実装）: agent がプロジェクトへ `cast.json` と台詞の一覧を書き、画面の「人物を取り込む」（または `POST …/cast/import`）で読み込ませる。形は上の通りで、agent は `source: {"by":"llm","model":"…"}` を付ける。取り込みは既存の人物の state を残す。
2. **MCP の道具**（実装済み）: 下の「LLM から使う」。

## LLM から使う（MCP の道具・スキル）

実装: `backend/app/project_lab/cast_tools.py`（`agent_mcp.py` が配る）。プロジェクトは agent の token（claims の project_id）で決まり、引数では選べない。結果は件数＋最大 5 行。

| 道具 | 引数 | 内容 |
|---|---|---|
| `control_deck.project_cast_import` | `relative_path` | プロジェクト内の cast.json を検証して取り込む。返り値 `{imported, errors[], warnings[], url}`。誤りが 1 つでもあれば何も取り込まず人物ごとの誤りを全部返す。warnings は Irodori の注意 |
| `control_deck.project_cast_status` | `person_id?` `status?` `stale_lines?` `limit?` | 読み取り専用。人物ごとの状態・採用した声の版・台詞の合格/要確認/外した/未評価・台詞が古い・失敗の理由と作業列。`sonicforge_ready` も返す |
| `control_deck.project_cast_request` | `person_id` `fix`(voice\|image\|both) `gender?` `age?` `note?` `caption?` `ref_text?` `image_prompt?` | 画面の「受け付ける」と同じ（固定・作業列）。受付済みは断る。採用は道具にない |
| `control_deck.project_cast_lines` | `action`(plan\|start) `mode`(rebuild\|review\|asr) `person_ids?` `expect_people` `expect_rows` | 見積りと開始。start は plan の人数・行数を渡さないと断る。rebuild は person_ids を省くと「台詞が古い人」だけ |

- 権限は画面の API と同じ: status は `project_lab.view`、他は `project_lab.run` と `workflows.run`。監査は `project_lab.cast.*`（metadata に `via: agent_mcp`）。
- **SonicForge が使えない（未導入・無効・止まっている）とき**: import・request・lines は一覧に出ず、呼んでも理由つきで断る。status は読めて `sonicforge_ready:false`。立ち絵（fix image/both、新しい人物）は MediaForge の `media.generate` も要る。画面の API も、作業列へ積む前に 409 で同じ理由を返す。
- 主の会話に載せる（子へ分けない）: 呼び出しは軽く（列へ積むだけ・出力は絞る）、GPU を直に要求する `sonic.*` とは違う。
- スキル `controldeck-cast-voice`: 人物と台詞を書く → import → request → 利用者へ画面のリンクを渡して聴いてもらう（採用は人）→ 見積りを見せて lines。Irodori の注意を含む。SonicForge が使えない環境では有効にならない。
