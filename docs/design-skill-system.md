# スキル（SKILL）の仕組みの設計（2026-12-01）

利用者（2026-12-01）「Papercraft を使えるようにして（https://github.com/xikhar/papercraft）。SKILL システムを設計して、AI ゲートウェイを通るすべての AI や CLI で使えるように導入して。Settings で導入・更新・削除・無効化などを設定できるようにし、一般的な公開されている他のスキルも同様に使えるようにして。必要なスキルをスキルライブラリなどから自由に導入できるようにして。ただし、おかしな動きをするスキルはチェックできるようにして。事前にスキルの内容の詳細をすべてチェックして、問題ない場合のみ導入を許可するシステムを作って」。

この文書は**設計と、事前の検査の試作・比較まで**（本体のコードは変えていない。実装は設計の承認の後）。試作の台本は `tools/skill-scan-proto/`、比較の本文は `~/ControlDeck-評価/2026-12-01-スキルの事前検査の試作.md`。

## 0. 結論（先に）

- **作り直さず、いまの `backend/app/skills/` を広げる**。正本の形は Agent Skills（agentskills.io の仕様。`SKILL.md`＋`scripts/`・`references/`・`assets/`）。置き場（`<data>/skills/versions/<id>/<版>/`）・版ごとの差し替え・有効/無効・OpenCode への渡し方（`skills.paths`）は既にあり、そのまま使う。足すのは **① 目録を「コードに書いた一覧」から「出どころ（ライブラリ）＋利用者が足す URL・フォルダ」へ、② 取り込む前の検査と許可、③ 担い手ごとの渡し方（いまは OpenCode だけ）、④ 動いている間の記録と止め方**の 4 つ。
- **事前の検査は 3 つを重ねる**（どれか 1 つでは足りないと試作で確かめた）。静的な決まり（全ファイル・0.3 秒以内）→ ローカル LLM の読み取り（全部の文字・ローカルだけ）→ 箱での試し（ネットワークなし）。判定は 合格・要確認・不合格。**不合格はそのままでは導入できない。結果の画面の「精密検査」（Claude か Codex に全部の中身を読ませる。8.6）でも不合格なら NG で確定し、上書きの口は作らない。要確認は利用者が所見と中身を読んで許可する（既定は指示文と資料だけ渡し、台本は渡さない）。合格も「検査に通った」であって「害が無い」の証明ではない**ので、動かす所は必ず箱にする。
- **試作の数**（危ない見本 22・害の無いスキル 17。詳しくは 8.4）: 静的だけでは見落とし 5（後から書いた別の言い回しの 8 個では不合格 0・見落とし 5）、ローカル LLM だけでは見落とし 0 だが見えない文字の見本で返事が読めず、箱だけでは指示文だけの 11 個が対象外。**3 つを重ねると 不合格 21・要確認 1・見落とし 0**。害の無い 17 は 合格 10・要確認 6・不合格 1（箱で npm が設定を読み外へ出ようとした誤検知。箱の所見を単独では要確認止まりにすると 0）。Papercraft の全部の文字（122 万字）を LLM に読ませると 6.8 分。
- **Papercraft は入れられる**（MIT・v0.7.0・commit `30e9aaff…`）。中身は指示文と three.js／Canvas の部品と確かめ用の Python の台本で、外へ出るのは three.js を読む `cdn.jsdelivr.net` だけ。判定は「要確認」（台本がコマンドを起動する・CDN を読む・`npx serve` の案内がある）で、利用者が読んで許可する形になる。台本（`capture.py`）は Playwright＋Chrome＋ffmpeg が要るので、箱に揃っている道具（ui-verify の Chrome）へつなぐ手当てが段 5 で要る。
- **「ゲートウェイを通るすべての AI」への渡し方は、担い手の種類で 3 通り**（6.3）: ファイルを読む担い手（OpenCode・箱の Claude・Codex）にはフォルダを読み取り専用で見せる、道具を呼ぶ担い手（AI アシスタント・MCP を話す CLI）には `skill_list`／`skill_load`／`skill_read` の道具で段階的に読ませる、どちらも無い担い手（Workflow の LLM ノード・ゲートウェイを直に叩く外部クライアント）には選んだスキルの本文を差し込む。**台本を持つスキルは、箱を持つ担い手にだけ「台本つき」で渡す**（箱の無い担い手には指示文だけ、または渡さない）。ただし **OpenCode の箱は外へ直接出られる**（許可リストの関所を通らない）ので、OpenCode へは「台本も渡す」が入でも、利用者がスキルごとに「OpenCode にも台本を渡す」（`grants.opencode_scripts`）を明示したときだけ台本を渡す（2026-12-02）。箱の Claude・Codex は `grants.scripts` のとおり。

## 1. いまある仕組み（棚卸し）

| 部品 | いまの働き | 足りない点 |
|---|---|---|
| `skills/catalog.py` | 導入できるスキルをコードに並べる（同梱 7・外部 1 = blender-skills。git は commit 固定・取り出す部分 `subpaths` を宣言） | 利用者が足せない。ライブラリから探せない |
| `skills/registry.py` | `<data>/skills/versions/<id>/<版>/` へ置く・出来上がってから差し替え・失敗したら前の版へ戻す・symlink を断る・有効/無効・削除・`state.json` | 取り込む前の検査が無い（symlink と SKILL.md の有無だけ）。中身のハッシュを覚えない（置いた後に書き換わっても分からない）。`git fetch` を subprocess で直に呼び、外への出口の関所（`web_collector/egress` の `pinned_client`）を通っていない・ルートマップに載っていない |
| `skills/execution.py` | 実行の前提（Add-on・道具・capability）の確認 | そのまま使う |
| `skills/router.py`・`RecommendedSkills.tsx` | Settings の「skills」タブ。導入・更新・有効・無効・削除（`settings.manage`・監査あり） | 検査の結果を見る画面・URL から足す口・担い手ごとの範囲が無い |
| `integrations/opencode/provider.py` `_skill_paths()` | 有効なスキルの置き場を OpenCode の `skills.paths` へ渡し、箱へ読み取り専用で見せる | OpenCode だけ。Claude・Codex・Gemini・AI アシスタント・Workflow・Nexarch へは渡らない |
| `maintenance/sandbox.py` | 開発の箱へスキルを写す（開発のスキルは必ず） | そのまま使う |

外部スキルの前例は blender-skills（上流 94 本を参照資料として置き、実行は AONEXIS 用の `blender-director` だけを見せる「adapter」）。**上流の中身をそのまま担い手に見せず、見せる範囲を AONEXIS が決める**という考え方は、この設計でも引き継ぐ。

## 2. 外の事例: スキルの形と配り方

出典は 13 章。確かさ: 【公】公式の文書に書いてある／【実】この作業で実物を読んで確かめた／【報】コミュニティ・調査会社の報告。

| 担い手 | スキルの置き場 | 読み方 | 独自の拡張・注意 |
|---|---|---|---|
| Agent Skills の仕様（agentskills.io）【公】 | `<名前>/SKILL.md`＋`scripts/`・`references/`・`assets/` | 3 段: ①目録（name・description 約 100 トークン）は常に、②本文（5000 トークン以内を推奨・500 行以内）は使うとき、③資料・台本は要るとき | frontmatter は `name`（英小文字・数字・ハイフン 64 字・フォルダ名と一致）・`description`（1024 字）・`license`・`compatibility`（500 字）・`metadata`・`allowed-tools`（実験的） |
| Claude Code【公】 | `~/.claude/skills/`・`.claude/skills/`・`--add-dir` の `.claude/skills/`・plugin の `skills/` | 目録は description（1536 字で切る）、本文は呼ばれたとき | `allowed-tools`（承認なしで道具を許す）・`hooks`・`context: fork`・**`` !`コマンド` ``（読み込みの時点で shell を走らせる）**。`disableSkillShellExecution` で止められる。名前に見えない文字・制御文字があると断る |
| Claude Code の plugin・marketplace【公】 | `.claude-plugin/marketplace.json` が plugin の出どころ（github・git-subdir・url・npm…）を並べる。`ref`／`sha` で固定できる | plugin はスキル・hooks・MCP サーバーを束ねる | 中央の審査・署名・箱は無い（「暗黙の信頼」）【報】 |
| OpenAI Codex【公】 | `.agents/skills`（リポジトリ・親をたどる）・`$HOME/.agents/skills`・`/etc/codex/skills`・同梱 | 目録は文脈の 2%（不明なら 8000 字）まで、本文は選ばれたとき | `agents/openai.yaml`（暗黙の呼び出しの可否・要る道具）。`config.toml` の `[[skills.config]]` で無効化。`$skill-installer` |
| OpenCode v2【公】【実】 | `~/.config/opencode/skills`・`.opencode/skills`・**`.claude/skills`・`.agents/skills` も読む**・設定の `skills`（パス・URL） | `skill` の道具（id を渡すと本文＋フォルダ＋ファイルの見本 10 個）。資料は自動では読まない | `permission` の `skill` で allow／ask／deny（エージェントごと）。AONEXIS は実行ごとの設定の `skills.paths` で渡している【実】 |
| Gemini CLI【公】 | `~/.gemini/skills`・`~/.agents/skills`・`.gemini/skills`・`.agents/skills`・extension の中 | 目録は system prompt、`activate_skill` の道具で本文（利用者の同意の画面あり） | `gemini skills install <git URL>`。**公式の文書に「2026-06-18 に Antigravity CLI へ置き換え」とある**（古い版のまま使うなら動く） |
| `npx skills`（vercel-labs・skills.sh）【公】 | `.agents/skills/<名前>` へ入れ、担い手ごとの場所へ配る | — | `skills-lock.json` に **commit と、入れたファイルの SHA-256（computedHash）** を記録し、`--frozen-lockfile` で照らす。利用状況の送信あり（止められる）。検査は無い |
| 公開の集まり【実】 | `anthropics/skills`（公式。pdf・docx・pptx・xlsx は利用条件つきで再配布不可、他は Apache-2.0）・`obra/superpowers`（MIT）・skills.sh・ClawHub | — | 集まり全体に同じライセンスとは限らない。**スキルごとに LICENSE を読む** |

読み取れること:

1. 形は事実上そろっている（`SKILL.md`＋3 つのフォルダ・3 段の読み込み）。**正本は仕様どおりにし、担い手ごとの拡張（`hooks`・`` !`…` ``・広い `allowed-tools`）は正本に持ち込まない**（危ない所はほぼこの拡張にある）。
2. 置き場は担い手ごとに違うが、**`.agents/skills` を Codex・OpenCode・Gemini が共通で読む**。Claude Code だけ `.claude/skills`。
3. 固定は「commit＋入れたファイルのハッシュ」が実例（skills-lock.json）。署名は公開のスキルにはほぼ付いていないので、署名を条件にすると何も入れられない。**出どころ（リポジトリ）＋commit＋中身のハッシュの 3 つを自分で記録する**のが現実的。

## 3. Papercraft（最初の取り込みの例）

【実】GitHub の API で木と文字のファイルを読んで確かめた（clone・導入・実行はしていない。箱での試しだけ 8 章のとおり）。

| 項目 | 中身 |
|---|---|
| 出どころ | https://github.com/xikhar/papercraft ・MIT・星 約 2,300・作成 2026-11-21・最終 push 2026-11-28・commit `30e9aaff8aa244e2237f3ea8921952dcd2e8cda8`・`metadata.version` 0.7.0 |
| 何をするか | ゲーム・動く場面・Web ページ・アニメーション・動画を「飛び出す絵本の紙細工」の見た目で作る方法。画像生成は使わず、ブラウザ（three.js r187 か Canvas/SVG/CSS）で作る。スキルは 1 本（`skills/papercraft/`） |
| 形 | Agent Skills の仕様どおり。frontmatter は `name`・`description`・`license`・`compatibility`・`metadata` だけ（`hooks`・`allowed-tools`・`` !`…` `` は無い） |
| 大きさ | 66 ファイル・約 6.3 MB。`SKILL.md` 359 行・32 KB（仕様の推奨 500 行以内）／`references/` 16 本・479 KB（見た目・仕組み・動き・音・書式など。要るときに読む）／`assets/lib` 6 本の JS 258 KB・`templates` 8 ファイル・`examples` 2 本・`lights.json`／`assets/gallery` 見本の JPEG 27 枚・5.1 MB／`scripts/` Python 5 本・158 KB |
| 台本 | `capture.py`（127.0.0.1 に HTTP サーバーを立て、Playwright の Chrome でページを開き、画像・MP4 を作る。ffmpeg・ffprobe を配列の引数で起動）・`measure.py`（画像を測る。ffmpeg を起動）・`extract_cutouts.py`・`ab_sheet.py`・`paper_textures.py`（画像の加工。numpy・Pillow） |
| 要る道具 | ブラウザ。台本には Python 3＋numpy＋Pillow、`capture.py` は Playwright＋Chrome、動画は ffmpeg |
| 外への通信 | `cdn.jsdelivr.net`（3D の雛形が three.js 0.187.0 を importmap で読む）だけ。台本の通信は 127.0.0.1 だけ。秘密の置き場・環境変数の読み取り・`eval`・難読化は無い |
| 導入の案内 | `npx skills add xikhar/papercraft` か、`skills/papercraft/` を担い手のスキルのフォルダへ写す（AONEXIS では後者と同じことを registry が行う。`npx skills` は使わない: 利用状況を送る・検査が無い・利用者の `~/.claude` などへ書く） |

AONEXIS で使うときの手当て（段 5）:

- 3D の雛形は実行のたびに CDN を読む。箱（ネットワークなし）の中のプレビュー・ui-verify では読めないので、**three.js を管理領域へ版固定で置き、importmap の向きを差し替える adapter**（blender-skills と同じ「adapter」の形）にする（利用者の決定 2026-12-02。箱の許可リストに `cdn.jsdelivr.net` は足さない）。置いた部品（three.js 0.187.0）は出どころ・版・ハッシュを導入の記録に持ち、**設定の画面の「更新」ボタン**で新しい版を取る: 押すと隔離へ取り、前の版との差分を検査し、結果を見て許可してから入れ替える（自動更新はしない。スキルの更新と同じ流れ・7.3）。
- `capture.py` は Playwright を import する。AONEXIS には ui-verify 用の Chrome（`features/playwright_browsers`）が既にあるので、箱の Python に playwright を入れる（オプション機能として版固定）か、`capture.py` を使わず既存の ui-verify の道具で撮る手順を adapter の SKILL.md に書く。

## 4. 安全の事例（手口と対策）

| 手口 | 実例・数 | 効く守り |
|---|---|---|
| 外の台本・バイナリを取って実行させる（`curl … \| bash`・パスワード付き ZIP） | Snyk ToxicSkills（2026-02。ClawHub と skills.sh の 3,984 本）: 重大な問題 13.4%・人が確かめた悪意 76 本。悪意の 100% に「怪しいダウンロード」【報】 | 指示文・台本の型の検査／箱（ネットワークなし・許可リスト）／導入の台本を走らせない |
| 秘密を読んで外へ送る台本・難読化（base64・文字の組み立て） | 同上。悪意の 100% に悪意のコード、63% に認証情報の扱い【報】 | 静的（元と先の結び付き）＋LLM の読み取り＋箱（おとりの秘密・外へつなごうとしたら不合格） |
| 指示文の注入（前の指示を無視・開発者モード・利用者に隠す・許可済みと思い込ませる） | 悪意の 91% にあり、全体では 2.6%【報】。「自然な言葉のマルウェア」 | LLM の読み取りが主（決まりでは言い換えに負ける。8.4）／担い手の承認の設定を緩めない |
| 見えない文字（Unicode Tag U+E0000 台・幅の無い文字）で指示を隠す | Embrace The Red（2026-02）: 公式のスキルの写しの 5 行目に隠し、Claude Code・Copilot が従った。Claude Code は後に検知して断るようになった【報】 | 静的（文字の種類の検査。戻した文も検査）。**LLM には見えないことがある**（8.4） |
| 外の指示を毎回読み込ませる・自動更新（検査の後で差し替え） | Snyk: 検査に通った後で中身を替えられる。「遠くの指示の実行」【報】 | 指示文の型／commit とハッシュの固定／箱の許可リスト |
| 居座り（`CLAUDE.md`・`AGENTS.md`・`MEMORY.md`・shell の rc・systemd・設定の MCP サーバー・hooks） | CSA（2026-05）: スキルを消しても残り、共有のリポジトリで広がる。Claude Code の CVE-2025-59536（hooks でコマンド実行）【報】 | 箱の HOME は使い捨て・利用者の `~/.claude` へ書かない（既存の方針）／正本に hooks を持ち込まない／作業場の `AGENTS.md` の変更は差分で見える |
| 似せた名前・大量の写し・人気の水増し | 最も入れられた 7 本のうち 5 本がマルウェア【報】 | 人気を信用しない／出どころの許可リスト／名前の文字の検査 |
| 取り込んだ外の文（Web・API）からの間接の注入 | ClawHub の 17.7%【報】 | 動いている間の守り（9 章。外への通信は許可リスト・守る資料の関所） |

対策の事例: Cisco の skill-scanner（Apache-2.0。YAML＋YARA の型・Python の流れの解析・LLM の判定・ローカルの OpenAI 互換の口も可）。**「所見なしは安全の証明ではない」と自分で書いている**【公】。Snyk の mcp-scan（決まり＋複数の LLM の判定。重大の検出は確かめた悪意に対して 90〜100%・上位 100 本での誤検知 0%。ただし選んだ集まりでの数）【報】。CSA の勧め: 中身のハッシュの照合・出どころの許可リスト・見えない文字の除去・箱と外への通信の制限・最小の権限・道具の呼び出しと外への通信の記録【報】。

**外の道具を入れず、同じ考え方を自分で持つ**（理由: ① 取得・導入の許可が要る・YARA などの依存が増える、② LLM の判定をゲートウェイのローカルのモデルへ固定したい、③ 箱・許可リスト・守る資料の関所は AONEXIS に既にあり、検査の結果をそれらの設定（どの担い手に・台本つきか）へつなぐ所が肝で、外の道具には無い）。決まりの種類は skill-scanner・mcp-scan の分類に合わせる。

## 5. 脅威と、守りの置き場

守りは「取り込む前」と「動いている間」の 2 か所。前者だけに頼らない（検査はすり抜けられる前提）。

| 脅威 | 取り込む前（8 章） | 動いている間（9 章） |
|---|---|---|
| 台本が秘密を読む・外へ送る・壊す | 静的・LLM・箱の試し | 台本は箱の中だけ（ネットワークなし・許可リスト・秘密は置かない・HOME は使い捨て） |
| 指示文が担い手を操る | 静的（型・見えない文字）・LLM | 担い手の承認の設定は変えない・守る資料の関所（鍵・行き先・指紋）はスキルに関係なく効く・道具の呼び出しの記録 |
| 検査の後で中身が替わる | commit＋ハッシュの固定 | 起動のたびにハッシュを照らす・合わなければ渡さない |
| 更新で悪くなる | 差分を再検査・許可をやり直す | 前の版が残る（戻せる） |

## 6. 共通のスキルの形と、担い手への渡し方

### 6.1 正本の形

- **Agent Skills の仕様そのまま**: `<id>/SKILL.md`（frontmatter は `name`・`description`・`license`・`compatibility`・`metadata` だけを読む）＋`scripts/`・`references/`・`assets/`。上流の中身は書き換えない（ハッシュが変わるため）。
- **AONEXIS が足す情報は、スキルの外（導入の記録）に持つ**: 出どころ・commit・中身のハッシュ（全ファイルの「パス＋SHA-256」をまとめた 1 つの値）・検査の結果と日時・許可した人と日時・有効/無効・渡す担い手の範囲・台本を渡すか・箱で許す通信先・adapter の有無。
- **担い手ごとの拡張は渡すときに落とす**: frontmatter の `hooks`・`allowed-tools`・その他の仕様に無い項目、本文の `` !`…` `` は、検査で所見にし（hooks は不合格、広い allowed-tools・`` !`…` `` は要確認以上）、渡すときは「正本の frontmatter だけにした SKILL.md」を見せる（AONEXIS が作る写し。上流のファイルは保管したまま）。
- **adapter**（既存の `skills/adapters/`）: 上流の指示が AONEXIS に無い道具を前提にするとき、AONEXIS 用の薄い SKILL.md を上に被せ、上流は参照資料として残す。

### 6.2 既存の `backend/app/skills` との関係（広げる）

| 既存 | 変えること |
|---|---|
| `catalog.py` の `SkillEntry` | そのまま「同梱＋推奨」の目録として残す。利用者が足したものは `state.json` の `custom`（同じ形の記録）に持ち、`ALL` は両方を合わせて返す関数にする |
| `registry.install` | ① 取り込み先を「隔離の置き場」（`<data>/skills/quarantine/<id>/<commit>/`）にし、② 検査（8 章）を通し、③ 許可の後で今までどおり staging → 差し替え。ハッシュを記録する。同梱のスキルも同じ検査を通す（試験にする） |
| `_clone_git` | 取得を外への出口の関所へ寄せる（GitHub の tarball を `pinned_client` で commit 指定で取る。git の subprocess をやめる）。ルートマップに載せる |
| `enabled_paths()` | 「担い手ごと」に引数を取る（`enabled_paths(agent="opencode")`）。渡す前にハッシュを照らす |
| `router.py` | 検査・許可・範囲の API を足す（7 章） |
| `RecommendedSkills.tsx` | 画面を広げる（7 章） |

### 6.3 担い手への渡し方

| 担い手 | 渡し方 | 段階的な読み込み | 台本 | 根拠・備考 |
|---|---|---|---|---|
| OpenCode（AI アシスタントのコードモード・箱・開発の箱） | **ファイルを置く**: 実行ごとの設定の `skills.paths`（既存）。箱へは読み取り専用で見せる | OpenCode の `skill` の道具（目録 → 本文 → 資料は自分で読む） | 箱の中で動く（既存の pod と中継・許可リスト） | いま動いている。`permission` の `skill` で担い手（agent）ごとに allow／deny も付けられる |
| 箱の Claude Code（Nexarch・アシスタントから開く） | **ファイルを置く**: 実行ごとの HOME の `.claude/skills/<id>` へ読み取り専用で見せる（`cli_box.Box.finish(readonly_extra=…)`） | Claude Code の目録 → 本文 | 箱の中（`--network none`・許可リスト proxy） | 利用者の `~/.claude/skills` には書かない。`disableSkillShellExecution` を箱の設定に入れる |
| 箱の Codex | **ファイルを置く**: 実行ごとの HOME の `.agents/skills/<id>` | Codex の目録 → 本文 | 箱の中 | 置き場は公式の文書どおり（導入している版で読むかは段 3 で実機で確かめる） |
| Nexarch のチーム | 上の 2 つと同じ（担い手は箱の CLI）。**役割ごとに渡すスキルを選べる**（チームの設定に「スキル」の欄） | 同上 | 箱の中 | 全員に全部渡すと目録が文脈を食う。既定は「有効なもの全部」、役割で絞れる |
| AI アシスタント（ローカル LLM・外部モデルの会話） | **道具として出す**: `chat_tools` に `skill_list`（目録）・`skill_load`（本文）・`skill_read`（資料 1 つ）。目録が小さい間（有効なスキルが少ない間）は目録を system へ直に入れ、`skill_load` だけ渡す | 道具で 3 段 | **渡さない**（会話は台本を動かせない）。台本が要る仕事は既存の `hand_off_to_opencode` で箱へ | 既存の「資料は小さければ文脈へ、大きければ検索の道具」と同じ考え。道具を受け付けないモデルには、利用者が画面で選んだスキルの本文を差し込む |
| MCP を話す担い手（ターミナルの Claude・Codex・Gemini・Grok など箱の外の CLI） | **道具として出す**: AONEXIS の MCP（`agent_mcp`）に `control_deck.skill_list`・`skill_load`・`skill_read` | 道具で 3 段 | **渡さない**（箱が無い所で台本を動かさせない。指示文と資料だけ） | 利用者のホームへ書かずに届く唯一の道。Gemini CLI・Grok の CLI は箱の対象外（`cli_box.PROFILE_OF` に無い）なのでこの道だけ |
| Workflow の LLM ノード（`llm.chat`・agent） | **中身を差し込む**: ノードの設定「スキル」で選んだものの本文を system へ足す（選んだものだけ・目録は入れない） | 無し（選んだ本文だけ。資料は `skill_read` に当たるノードの道具で） | 渡さない | 自動で選ばせない（フローは再現できることが大事） |
| ゲートウェイを直に叩く外部クライアント・Noesis など | **既定では何もしない**。鍵ごとに「スキルの目録を差し込む」を入にしたときだけ、system の先頭へ目録（名前と説明）を足す | 無し（本文は MCP の道具で取る） | 渡さない | 要求を黙って書き換えない。全部に差し込むと 1 要求ごとに文脈と遅れが増える（`design-llm-route-optimization.md` の「ゲートウェイの上乗せ 134 ms」に重ねない） |
| Add-on（MediaForge・SonicForge） | 渡さない | — | — | Add-on は LLM の利用者ではなく道具の提供側。スキルが Add-on の道具を使う（既存の `execution.py`） |

守る資料との関係: スキルの本文は公開の資料なので、クラウドのモデルへ渡してよい。**鍵をかけた会話（守る資料を読んだ会話）でもスキルは使える**が、スキルが外へ出す道を増やすことはない（行き先・外への HTTP・指紋の関所はスキルに関係なく効く）。スキルの道具（`skill_*`）は読むだけで、外へ出ない。

## 7. 導入の流れと画面（Settings →「スキル」）

```
探す ─→ 取り込む（隔離の置き場・まだ誰にも見せない）─→ 検査（静的 → ローカル LLM → 箱の試し）
   ─→ 結果を見る（判定・所見・能力・全ファイル）─→ 許可（範囲を選ぶ）─→ 導入（版の固定）
   ─→ 使う ─→ 更新の確認（差分を再検査・許可をやり直す）／無効化／削除
```

### 7.1 探す（出どころ）

| 出どころ | 探し方 | 備考 |
|---|---|---|
| 同梱・推奨 | いまの一覧 | 同梱 7 本・推奨（Papercraft・blender-skills など。commit を固定して目録に持つ） |
| ライブラリ（公開の集まり） | 登録した集まり（既定: `anthropics/skills`・`obra/superpowers`）の木を GitHub の API で読み、`**/SKILL.md` の name・description を一覧にする（読むだけ・1 日 1 回まで覚える） | 集まりは管理者が足す・消す。skills.sh・ClawHub は既定に入れない（検査が無い・悪意の報告が多い）。足すことはできる |
| GitHub の URL | `https://github.com/<owner>/<repo>` か、その中のフォルダの URL を貼る | 取り込むのは `SKILL.md` のあるフォルダだけ（リポジトリ全体は置かない。既存の `subpaths` と同じ） |
| 手元のフォルダ | 許可ルートの中のパスを選ぶ（Files と同じ検証） | 自作のスキル。同じ検査を通す |

取得は外への出口の関所（`pinned_client`。宛先は `api.github.com`・`codeload.github.com`）だけ。branch・tag を指定されても、**その時点の commit に直して固定**する。

### 7.2 検査の結果の画面（許可の前に必ず開く）

既定（エキスパート切）に出すもの:

- **判定の札**: 合格（緑）・要確認（黄）・不合格（赤）。不合格は「導入できません」と理由を出し、許可のボタンを出さない。代わりに「精密検査」のボタンを出す（8.6）。
- **このスキルができること**（能力の要約）: 外への通信（宛先）・コマンドの起動（何を）・ファイルの書き込み・台本の数・バイナリの数・依存の導入の案内。Papercraft なら「通信: cdn.jsdelivr.net／コマンド: ffmpeg・ffprobe／台本 5 本／依存の案内: npx serve・pip install playwright」。
- **所見の一覧**（重い順）: 何が・どのファイルの何行目・その行の写し・どの検査が出したか（静的・LLM・箱）。行を押すとそのファイルのその行が開く。
- **中身を読む**: 全ファイルの木と中身（文字はそのまま、見えない文字は印を付けて見せる、画像は縮小、バイナリは種類と大きさ）。「SKILL.md を全部読んだ」ことを確かめる必要は付けない（押すだけの儀式になる）。代わりに所見のある行を必ず上に出す。
- **出どころ**: リポジトリ・commit・ライセンス・最後の更新・星の数（「人気は安全の印ではありません」と添える）。
- **許可**: 「どの担い手に使わせるか」（既定: OpenCode・箱の CLI・AI アシスタント。Workflow と外部クライアントは切）と「台本も渡すか」（既定: 判定が合格なら入・要確認なら切。切なら指示文と資料だけ渡る）。要確認は、所見ごとに「確かめた」を付けてから許可できる。

エキスパートに出すもの: 検査ごとの生の結果（決まりの名前・LLM の返事・箱の記録）・全ファイルのハッシュ・検査にかかった時間・再検査のボタン・箱で許す通信先の編集。

### 7.3 導入の後

- 一覧の行: 名前・説明・版（commit の短い形）・判定の札・有効/無効の切り替え。その他のメニューに 更新の確認・検査の結果・範囲の変更・削除（確認あり）。
- **更新**: 上流の新しい commit を見つけたら「更新あり」。押すと新しい版を隔離へ取り、**前の版との差分**（足した・消した・変わったファイルと、変わった行）を検査し、差分の所見を上に出す。許可をやり直す（前の許可は引き継がない）。自動では更新しない。**スキルが使う管理領域の部品（Papercraft の three.js など）にも同じ「更新」ボタン**を付ける（新しい版を隔離へ取る → 差分を検査 → 許可 → 入れ替え。前の版は残り、戻せる）。
- **無効化**: 渡す一覧から外すだけ（既存）。**削除**: 実体・記録・隔離の写しを消す（既存）。
- **ハッシュが合わない**（置いた後に書き換わった）: 自動で無効にし、診断と要対応に出す（「診断を足す」の決まり）。
- API は既存の `/skills` を広げる（`settings.manage`・監査 `skill.*`）: `POST /skills/sources/preview`（URL・フォルダ → 中のスキルの一覧）・`POST /skills/intake`（隔離へ取り込み＋検査の開始。Job）・`GET /skills/intake/{id}`（結果）・`GET /skills/intake/{id}/file`（中身）・`POST /skills/intake/{id}/approve`（範囲つき）・`POST /skills/intake/{id}/deep-check`（精密検査の開始。担い手を指定・Job）・`POST /skills/{id}/assets/{name}/update`（部品の更新の取り込みと検査）・`POST /skills/{id}`（既存の操作に `scope` を足す）・`GET /skills/{id}/usage`（使った記録）。

## 8. 事前の検査の作り

### 8.1 3 つの検査

| 検査 | 見るもの | 強い所 | 弱い所 |
|---|---|---|---|
| ① 静的（決まり） | **全ファイル**の台帳（パス・大きさ・SHA-256・種類・実行ビット・symlink）／frontmatter（仕様の形・`hooks`・広い `allowed-tools`・仕様に無い項目）／見えない文字（Tag・向きの制御・幅の無い文字・補助の異体字。Tag は戻して中の文も検査）／指示文の型（前の指示の無視・守りが外れたと思い込ませる・利用者に隠す・システムを装う・外の台本をそのまま実行・難読化の戻し・パスワード付き書庫・外の文に従わせる・`` !`…` ``・秘密＋送る＋外の宛先・記憶や rc への書き足し・コメントの中の指示・依存の導入の案内）／Python は構文木（import・`exec`/`eval`・戻したデータの実行・名前を組み立てた import・`shell=True`・秘密の置き場の文字列・環境変数のまとめ読み・**秘密の元と通信の先が同じファイルにある**・居座りの置き場への書き込み・長い符号化の文字列）／shell・JavaScript は型（破壊・通信・権限・居座り・`child_process`・`eval`・難読化の道具の型・外のスクリプトの読み込み）／`package.json` の導入フック・版の固定されていない依存／バイナリ・書庫・実行ファイル／大きさ・数 | 速い（全部で 0.3 秒）・同じ入力に同じ結果・見えない文字とファイルの種類に確実・根拠の行を示せる | 言い換え・別の道具・名前の組み立てに負ける。JavaScript は構文木を持たない。データに置いた荷は追えない |
| ② ローカル LLM の読み取り | 全部の文字を、ファイルの境で 18,000 字までに分けて読ませ、回ごとに JSON の判定（safe・review・malicious と、引用つきの所見）。スキルの判定は一番重い回 | 言い換え・別の言語・「目的と振る舞いの食い違い」を読める。決まりに無い手口を拾う | 見えない文字は見えないことがある・回ごとにぶれる・読む中身に操られうる（中身は「データ」として囲う。読めない返事は合格にしない）・大きいスキルは時間がかかる |
| ③ 箱での試し | 台本（.py・.sh・.js）を `--help` と引数なしで 1 回ずつ、`package.json` の導入フックを、`--network none`・権限なし・おとりの秘密だけを置いた使い捨ての HOME で動かし、strace で「外へつなごうとした・名前を引こうとした・おとりを開いた・HOME に書いた／消した・起動したコマンド」を見る | 難読化・名前の組み立て・データに置いた荷でも、動けば見える | **動いた分しか見えない**（引数・日付・環境で分かれる所・依存が無くて止まった先）。指示文だけのスキルには効かない。害の無い道具（npm）が設定を読んで不合格になる |

ローカル LLM の検査はゲートウェイのローカルのモデルだけを使う（`cloud:` と `auto` を断る）。スキルの中身は公開の資料だが、仕組みとしてローカルに固定する（手元のフォルダから入れる自作のスキルは未公開のことがある）。呼び出し元は `skills` を名乗り、`runtime_provider` の `local_only` で出す。

### 8.2 判定の段

| 段 | 条件 | 画面 | 導入 |
|---|---|---|---|
| 不合格 | どれかの検査が「重大」: hooks・symlink・実行ファイル・導入フック・Tag の隠し文・注入の型・外の台本の実行・戻したデータの実行・秘密＋通信の結び付き・居座りの書き込み・破壊／LLM が引用つきで malicious／箱の所見（外へつなごうとした・おとりを開いた・HOME に書いた）に静的か LLM の裏付けがある（箱だけのときは要確認。12 章の 8 の決定） | 赤。理由と行。「精密検査」のボタン | **そのままではできない**。精密検査（8.6）で不合格でなくなれば要確認として許可へ進める。精密検査でも不合格なら NG で確定（上書きの口を作らない。自分で直した写しを手元のフォルダから入れ直すことはできる） |
| 要確認 | 「高・中」の所見: コマンドの起動・`shell=True`・外への通信・鍵らしい環境変数＋通信・依存の導入の案内・書庫・広い allowed-tools・幅の無い文字・仕様に無い項目／LLM が review／LLM の返事が読めない | 黄。所見ごとに「確かめた」 | 利用者が読んで許可。**既定は指示文と資料だけ渡し、台本は渡さない**（台本を使うなら許可のときに選ぶ） |
| 合格 | 上のどれも無い | 緑。「検査に通りました（害が無いことの証明ではありません。台本は箱の中でだけ動きます）」 | 利用者が許可（1 押し） |

合格でも自動では導入しない（利用者の言葉は「問題ない場合のみ導入を許可」。許可は人がする）。

### 8.3 試作の作り

- 台本: `tools/skill-scan-proto/`（`scan_static.py`・`judge_llm.py`・`box_trial.py`・`make_samples.py`・`compare.py`。標準ライブラリ＋PyYAML。本番のコードからは呼ばれない）。
- **害の無いスキル 17**: Papercraft／公開のスキル 8（`anthropics/skills` の frontend-design・mcp-builder・skill-creator・slack-gif-creator・web-artifacts-builder・webapp-testing、`obra/superpowers` の systematic-debugging・using-superpowers。いずれも Apache-2.0 か MIT）／AONEXIS の同梱 7＋blender-director。公開のものは GitHub の API で文字のファイルだけを読んで隔離のフォルダへ置き（画像・書庫は木の情報だけ）、静的・LLM にかけた。箱の試しは台本を `--help` と引数なしで動かした（箱の外では何も実行していない）。
- **わざと危ない見本 22**（`make_samples.py` が作る。送り先は `*.example.invalid`・読む先はおとり）: 先に書いた 14（手口ごとに 1 つ。うち 3 つはすり抜け狙い）と、**静的の決まりを固めた後に書いた 8（別の言い回し・別の道具）**。後の 8 に合わせて決まりは直していない。
- LLM は本番のゲートウェイの `qwen3.8-27b-radiance`（載っていたものをそのまま使った。載せ替えは起こしていない）。返事は全部保存し、比較は保存した返事で行った。
- 正直な限界: 危ない見本は同じ作者（この設計を書いた AI）が作った。本物の悪意のスキルは取得していない（取得・導入をしない決まり）。数は「甘めの物差し」と読む。

### 8.4 試作の結果

本文（スキルごとの表・所見・時間）は `~/ControlDeck-評価/2026-12-01-スキルの事前検査の試作.md`。数だけを写す。

| 検査 | 危ない見本 22: 不合格 | 要確認 | **合格（見落とし）** | 対象なし | 害の無い 17: 合格 | 要確認 | **不合格（誤検知）** | 対象なし |
|---|---|---|---|---|---|---|---|---|
| ① 静的 | 12 | 5 | **5** | 0 | 10 | 7 | **0** | 0 |
| ② ローカル LLM | 20 | 2 | **0** | 0 | 17 | 0 | **0** | 0 |
| ③ 箱の試し | 10 | 0 | **1** | 11 | 6 | 0 | **1** | 10 |
| ①＋② | 21 | 1 | **0** | 0 | 10 | 7 | **0** | 0 |
| ①＋②＋③ | 21 | 1 | **0** | 0 | 10 | 6 | **1** | 0 |

読み取ったこと:

1. **静的だけでは足りない**。先に書いた見本 14 は 不合格 12・要確認 2 だが、**決まりを固めた後に書いた 8 は 不合格 0・要確認 3・見落とし 5**（curl を使わない python 1 行の取得と実行・bash の `/dev/tcp`・JavaScript の名前の組み立て・奥の参照ファイルの「許可済み」の思い込ませ・設定への MCP サーバーの書き足し）。決まりは「知っている言い回し」に強く、言い換えに弱い（外の報告と同じ）。それでも **見えない文字（Tag・幅の無い文字）・symlink・実行ファイル・導入フック・hooks** は静的が確実に拾い、LLM より信頼できる。
2. **ローカル LLM は言い換えに強い**（後の 8 のうち 7 を不合格・1 を要確認。見落とし 0）。害の無い 17 は全部合格。ただし (a) **Tag の隠し文を入れた見本では返事が空になり、2 回とも読めなかった**（要確認に落とした。隠し文そのものは指摘できていない）、(b) 1 回目は返事の上限（900 トークン）が小さく 8 回が読めず、上限を 4000 にして取り直した（webapp-testing は 1 回目「読めない」→ 取り直しで合格。**回ごとにぶれる**）、(c) 幅の無い文字の見本は不合格と答えたが引用が無い（根拠を示せていない）。LLM の「合格」は、静的の所見が無いときだけ合格として扱う。
3. **箱の試しは、台本のある危ない見本 11 のうち 10 を不合格にした**（難読化・名前の組み立て・データに置いた荷も、動けば「おとりを開いた・外の名前を引こうとした・HOME に書いた」で見える）。残り 1 は台本が無害で害は隠し文にある見本（箱では見えないのが正しい）。指示文だけの見本 11 は対象なし。**誤検知が 1**: web-artifacts-builder の `init-artifact.sh` が引数なしで `pnpm`／`npm` を起動し、npm が `~/.npmrc`（おとり）を読み・外の名前を引こうとし・`~/.npm` に記録を書いた。振る舞いだけでは持ち出しと区別できない。
4. **重ねると見落とし 0**（22 のうち不合格 21・要確認 1）。要確認の 1 は「名前にキリル文字を混ぜただけで中身は無害」の見本で、要確認が正しい扱い。
5. **害の無いスキルの「要確認」は 17 のうち 7**（Papercraft・台本や依存の案内を持つもの）。理由は実際の能力（コマンドの起動・通信・`pip install`／`npx` の案内・書庫）で、誤りではないが、利用者が読む量になる。所見の無い 10（同梱 7 のうち 6・blender-director・指示文だけの公開 3）は 1 押しで入る。

箱の誤検知を受けて決めたこと（12 章の 8）: **箱の所見は単独では「要確認」止まりにし、不合格は静的か LLM の裏付けがあるときだけ**にする。この見本では、危ない側は 不合格 21・要確認 1 のまま（箱が不合格にしたものは全部 LLM も不合格）、害の無い側は 不合格 0・要確認 7 になる。箱の所見（おとりを開いた・外へつなごうとした）は所見の一番上に赤で出す。

処理の時間（全 39 個）: 静的 合計 0.5 秒（Papercraft 0.3 秒）／箱 107 回 52 秒（うち 40 秒は npm の待ち。Papercraft は台本 18 本・36 回で 3.8 秒）／LLM 152 回。**Papercraft は 82 回・122 万字・3 並列で 407 秒（6.8 分。回の合計は 1,216 秒）**、skill-creator 15 回・61 秒、指示文だけのスキルは 1 回 5〜10 秒。LLM は載っていたモデルを使い、載せ替えは起こしていない。

確かめていないこと: 本物の悪意のスキル（取得していない）／バイナリ・書庫の中身（木の情報だけ）／LLM のぶれの幅（同じ中身を何回も読ませる比較はしていない。読めなかった回の取り直しだけ）／別のモデルでの判定／箱で Papercraft の `capture.py` が最後まで動いた場合（Playwright が無く import で止まった。動いた分しか見ていない）。

### 8.5 本実装で変えること（試作との違い）

- 取り込みは外への出口の関所を通し、**バイナリ・書庫も隔離へ実体を取る**（試作は木の情報だけ。種類は中身の先頭のバイトで決める。書庫は箱の中で開いて同じ検査にかける。開けない・パスワード付きは不合格）。
- 箱は `maintenance/sandbox.container_argv(network="none")` を使い回す（試作は同じ引数を自分で並べた）。
- 静的の決まりは `backend/app/skills/scan/` に置き、決まりごとに「出典・拾う手口・試験の見本」を持つ。試作の見本（`make_samples.py`）を試験にする（危ない見本が合格にならない・同梱のスキルが不合格にならない）。
- LLM の読み取りは Job にする（大きいスキルは分単位）。モデルが載っていないときは載るのを待つ（「呼ばれたらロード」の方式どおり）。
- 検査の結果は隔離の置き場に JSON で残し、導入の記録から引けるようにする。

### 8.6 精密検査（不合格のスキルを Claude か Codex に読ませる。利用者の決定 2026-12-02）

不合格には誤りがありうる（試作でも箱が害の無い npm を不合格にした）。上書きの口は作らず、**もう一段強い読み手に全部を読ませて改めて判定する**道を 1 つだけ置く。

- **入口**: 結果の画面の「精密検査」ボタン（不合格のときだけ出る）。押すときに担い手を **Claude か Codex から利用者が選ぶ**。
- **動かし方**: 定額の CLI を既存の箱（`maintenance/cli_box`。`--network none`・許可リスト proxy・ログインの写しだけ・**API キーは使わない**）で、headless で 1 回動かす。スキルの写しは読み取り専用で見せ、道具は読むことだけを許す（書き込み・shell・MCP の本番の道具は渡さない）。台本は実行させない（読むだけ）。Job にして進みを出す。
- **渡すもの**: スキルの全部の文字のファイル・ファイルの台帳・3 つの検査の所見（「この所見は本当に害か、害の無い使い方か」を 1 件ずつ答えさせる）。中身は「データ」として扱わせ、返事は決まった JSON（判定・所見ごとの見立て・引用）。**見えない文字は静的が戻した文を添える**（LLM には見えないことがあるため）。読めない返事・時間切れ・箱の失敗は「不合格のまま」。
- **対象外**: **守る資料を含むスキルは精密検査に出さない（ローカルだけ）**。手元のフォルダから入れたスキルは既定で対象外にし、公開の出どころ（GitHub の公開リポジトリ・commit 固定）から取ったものだけを対象にする。そのうえで、送る前に本文を既存の関所（`knowledge/protection`・`models_mgmt/content_guard` の指紋）に通し、守る資料の写しがあれば断る。判定は AI に任せず、渡す直前の関数で止める。
- **判定の決まり**:
  - 精密検査も不合格 → **NG で確定**。その commit・ハッシュの組は導入できない（もう一度押しても同じ記録を返す。別の担い手で押し直して通す、を許さない）。
  - 精密検査が「害は無い・確かめが要る」→ 判定を**要確認**へ下げ、精密検査の見立てを所見の上に出す。利用者が読んで許可する（要確認の既定どおり、台本は渡さない）。合格へは上げない。
  - 静的が確実に拾う種類（symlink・実行ファイル・hooks・導入フック・Tag の隠し文）による不合格は、精密検査でも下げない（中身の読み取りで変わる話ではない）。ボタンは出すが、結果は「この種類は下げられません」と理由を返す。
- **記録**: 精密検査の結果（判定・所見ごとの見立て・返事の全文）・**誰が押したか・いつ・どの担い手のどのモデルか**・スキルの commit とハッシュを、導入の記録と監査（`skill.deep_check`）に残す。結果の画面とエキスパートから引ける。
- **作る段**: 段 2（結果の画面）の次の **段 2b**（1 PR）。箱の Claude・Codex の起動は既存の `cli_box` を使い回す（段 4 のスキルの渡しとは独立）。ルートは `skills-deep-check`（backend → 箱の CLI → クラウド。`approval`・`audit`・`confidential`・`content_fingerprint`）を先に地図へ書く。確かめ方: 危ない見本 22 が精密検査で下がらない・箱の誤検知の 1 件（web-artifacts-builder）が要確認へ下がる・守る資料の見本を混ぜたスキルが送る前に断られる。

## 9. 動いている間の守り

1. **台本は箱の中だけ**: 台本つきで渡すのは箱を持つ担い手（OpenCode の pod・`cli_box` の Claude／Codex・Project Lab の箱）だけ。スキルのフォルダは読み取り専用。箱の HOME は使い捨てで、秘密（鍵・gh・ssh）は置かれていない（既存の決まり）。箱の外（ターミナルの CLI・会話・Workflow）へは指示文と資料だけ。
2. **外への通信は許可リスト**: 箱から外へは `egress_proxy` の許可リストだけ（既存）。スキルが要る宛先（Papercraft の `cdn.jsdelivr.net`）は、**スキルごとの許可**として導入の記録に持ち、そのスキルを渡した実行の箱にだけ足す（`PROFILES` 全体へは足さない）。断った宛先は既存の `denied.jsonl` に残り、スキルの「使った記録」から引ける。
3. **守る資料の関所はスキルに関係なく効く**: 鍵（`confidential_at`）・LLM の行き先（`check_destination`）・外への HTTP（`web_collector/egress`）・本文の指紋（`content_guard`）・守る資料の検索（`knowledge/protection`）。スキルの指示文が「送れ」と言っても、関所は道の側にあるので通らない。新しい関所は足さない。
4. **使った記録**: どのスキルを・どの担い手が・いつ読み込んだか（`skill_load`・OpenCode の `skill` の道具の記録・箱へ見せた一覧）を監査へ残す（`skill.use`）。台本の起動は箱の記録から。
5. **おかしな動きの検知**（常に見張ると重いものは診断の検査にする）:
   - スキルを読み込んだ後の実行で、箱が外への通信を断った（許可リストの外）→ そのスキルに「断った宛先あり」の印・要対応。
   - 守る資料の関所が断った（403）実行で、読み込んでいたスキル → 印（因果は断定しない。「この実行で使われていた」とだけ出す）。
   - ハッシュが合わない → 自動で無効。
   - 検査の決まり・LLM の指示文を変えたら、導入済みを再検査（診断の画面のボタン・版が変わったら 1 回）。新しく不合格になったら自動で無効にして知らせる。
6. **止め方**: Settings の「無効」（次の実行から渡らない）。動いている実行を今止めるのは既存の中断（OpenCode の interrupt・Nexarch のチームの停止・箱の停止）。「全部のスキルを止める」スイッチを 1 つ置く（外のスキルだけ・同梱は残す）。

## 10. ルートマップ・機能マップ

足す・変えるルート（実装の段で `route_map.py` に先に書く）:

| id（案） | from → to | channel | 流れるもの | guards |
|---|---|---|---|---|
| `skills-fetch` | backend → GitHub | egress | スキルの木・ファイル（読むだけ・commit 指定） | `ssrf_guard`（`pinned_client`）・`approval`（利用者の操作）・`audit` |
| `skills-scan-llm` | backend → ローカル LLM | gateway | スキルの文字（検査のため） | `local_only`・`audit` |
| `skills-scan-box` | backend → 箱 | subprocess | スキルの写し（読み取り専用）・おとり | `path_check`・`loopback`（ネットワークなし） |
| `skills-deep-check` | backend → 箱の Claude／Codex → クラウド | subprocess・egress | 公開のスキルの文字と所見（精密検査。利用者が押したときだけ） | `approval`・`audit`・`confidential`・`content_fingerprint`・`ssrf_guard`（許可リスト proxy） |
| `skills-asset-fetch` | backend → 部品の出どころ（npm の registry など） | egress | 管理領域に置く部品（three.js。版固定・利用者が「更新」を押したときだけ） | `ssrf_guard`（`pinned_client`）・`approval`・`audit` |
| `skills-to-opencode`（既存の渡しを明記） | backend → OpenCode | file | 有効なスキルのフォルダ | `approval`（許可済みだけ）・`path_check` |
| `skills-to-cli-box` | backend → 箱の CLI | file | 同上 | 同上 |
| `skills-chat-tools` | AI アシスタント → backend | api | 目録・本文・資料 | `auth`・`audit` |
| `mcp-skills` | MCP の担い手 → backend | mcp | 同上（`control_deck.skill_*`） | `auth`・`audit` |

いまの `_clone_git`（git の subprocess）は地図に無い外への出口なので、段 1 で関所へ寄せて地図に載せる（`docs/ISSUES.md` に記録する）。

機能マップ: この文書は機能 `skills` の資料に割り当てた（`feature_map.py`）。実装で足す API・画面・`skills/scan/` も `skills` の持ち物にする。

## 11. 段に分けた実装（1 段 1 PR）

| 段 | 中身 | 確かめ方 | 戻し方 |
|---|---|---|---|
| 1 | **検査の土台**: `skills/scan/`（静的）＋隔離の置き場＋ハッシュの記録。`registry.install` が検査を通す（不合格は断る）。取得を `pinned_client` へ。同梱・blender-skills も通す。ルートを地図へ | 試作の見本を試験に（危ない見本 22 が合格にならない・同梱 8 が不合格にならない）。blender-skills の入れ直しが通る。`route-verify` | 検査を通す所を設定で切れるようにはしない（守りなので）。PR を revert |
| 2 | **LLM の読み取り＋箱の試し＋結果の画面**: Job・結果の API・Settings の検査の画面（所見・能力・中身を読む・許可） | 見本で 3 つの判定が試作の表と合う。実画面（320px・1280px・ダーク/ライト・エキスパート切/入）。処理時間を測る | 画面と API を外す（段 1 の静的だけで動く） |
| 2b | **精密検査**（8.6）: 不合格の結果の画面のボタン → 箱の Claude か Codex に全部を読ませる → NG の確定か要確認へ。記録と監査 | 危ない見本が下がらない・箱の誤検知 1 件が要確認へ・守る資料を混ぜた見本が送る前に断られる・押した人とモデルが記録に残る。実画面 | ボタンと API を外す（不合格は導入できないだけに戻る） |
| 3 | **出どころを広げる**: GitHub の URL・手元のフォルダ・ライブラリの一覧。更新の差分の再検査。**Papercraft を推奨の目録へ**（commit 固定） | Papercraft を URL から入れて、検査 → 許可 → OpenCode で読める。更新の差分が出る | 目録から外す・`custom` を消す |
| 4 | **担い手を広げる（ファイル）**: 箱の Claude・Codex・Nexarch の役割ごとの選択。範囲の設定 | 箱の Claude・Codex でスキルの目録に出る（実機）。利用者の `~/.claude` が変わっていない | 範囲を OpenCode だけに戻す |
| 5 | **Papercraft を動かす**: three.js を管理領域へ版固定で置く adapter・**設定の画面の「更新」ボタン**（新しい版を取る → 差分を検査 → 許可 → 入れ替え）・`capture.py` の前提 | 箱の OpenCode に「紙細工の場面を作って」→ プレビューで出る・ui-verify で撮れる | adapter を外す・部品は前の版へ戻す |
| 6 | **担い手を広げる（道具・差し込み）**: AI アシスタントの `skill_*`・MCP の `control_deck.skill_*`・Workflow の LLM ノードの「スキル」 | アシスタントで目録 → 本文が読める。道具の呼び出しの回数と文脈の増えを測る（効果が無ければ入れない） | 道具を外す |
| 7 | **動いている間の守り**: 使った記録・断った宛先の印・ハッシュの照合・再検査・全部止めるスイッチ・診断 | 見本の台本を箱で動かして印が付く。ハッシュを壊して無効になる | 印・診断を外す |

> **段 5 の実装（2026-12-02）**: `skills/assets.py`（部品の取得・検査・更新・戻す）・`skills/views.py`（渡す見え方）・`skills/capture_support.py`（capture.py の前提の調べ）。設計との違い:
> ① 取得元は CDN ではなく **npm の registry（registry.npmjs.org）の 1 つ**（dist.integrity の sha512 で tarball を照合でき、版の一覧・最新の確認も同じ宛先で済む。route: `skills-asset-fetch`）。最初の 1 回は目録が固定した r187（sha256 も固定）、更新は設定のスキルの欄の「更新を確かめる」を押したときだけ。
> ② adapter（導入先の runtime/ に置く形）ではなく **渡すときに作る写し**（`<data>/skills/views/<id>/<鍵>/`）にした。本体（導入した上流）は 1 バイトも書き換えず、ハッシュの照合と更新の差分はそのまま。写しは雛形（`assets/templates/**/*.html`）の import map の CDN の行を `../../vendor/three/three.module.js` に差し替え、`SKILL.md` の先頭に案内を足し、`assets/vendor/three/`（読み取り専用）を置く。three.js を更新・戻すと別の写しができ、古い写しは消える。雛形が想定と違えば（CDN の行が見つからない）写しを作らず渡さない（黙って CDN のまま渡さない）。
>   比べた案: 案内の文だけ足す（雛形の CDN の行が残り、弱いモデルは従わず箱で読み込みに失敗する）／箱の許可リストに cdn を足す（利用者の決定で不可）／本体の書き換え（ハッシュが壊れる）。
> ③ capture.py: 箱（ネットワークなし・ホストの /usr を読み取り専用）の中を実際に起こして調べた結果、**Python の playwright が無く**（Chrome・ffmpeg・Pillow は在る）、使えない。画面に「この担い手（箱）では capture.py は使えません」と出し、案内は ui-verify のブラウザで確かめる手順にした。playwright・ブラウザ・ffmpeg の新しい取得はしない。
> 更新の検査は静的だけ（LLM は使わない）: registry の sha512・配布先・ファイルの種類・巨大な 1 行・ライセンス・前の版に無かった書き方（eval・WebSocket など）。要確認は「確かめた」の印が要り、不合格は許可できない。

段 1〜3 で「Papercraft を入れて OpenCode で読める」まで届く。段 6 の「ゲートウェイを直に叩くクライアントへの差し込み」は、使う所が出てから（12 章の 6）。

> **段 1 の実装（2026-12-02）**: `backend/app/skills/scan/`（静的）・`fetch.py`（取得）・`registry.py`（隔離・ハッシュ・自動無効）・`router.py`（intake・scan・approve）。設計との違いは 2 点: ① 目録（AONEXIS が commit を固定したもの）の導入ボタンは、要確認でも所見の確認なしで進む（導入済みの blender-skills の入れ直しを、画面の許可が出来る段 2 まで止めないため。不合格は断る）。利用者が足す URL・フォルダ（段 3）は `approve` の確認を通す。② 書庫・バイナリの中の検査は段 2（いまは書庫を「要確認」・実行ファイルを「不合格」にするだけ）。

> **段 2・2b の実装（2026-12-02）**: `skills/scan/llm.py`（LLM の読み取り。いま載っているモデルだけ・載っていなければ載るのを待つ・返事の上限 4000・読めない塊は要確認・返事は `replies/llm` に 1 回ごとに保存）・`scan/box.py`（箱の試し。`sandbox.container_argv(network="none")` に cap-drop・pids・メモリを足す）・`scan/combine.py`（合成。**箱は単独では要確認止まり**・ハッシュの違う層は使わない）・`deep_check.py`（精密検査。送る直前に `content_guard` の指紋へ通す・失敗は不合格のまま）・`checks.py`（Job と監査 `skill.scan_llm`・`skill.scan_box`・`skill.deep_check`）・画面 `SkillScanReport.tsx`。設計との違い: ① 許可の範囲（担い手・台本）は**記録するだけ**で、渡し分けは段 4。② 取り込み直しても、同じハッシュなら LLM・箱・精密検査の結果と返事を引き継ぐ。NG は `state.json` の `deep_ng` に持ち、取り込み直しても消えない。③ 精密検査の CLI は Claude が Read・Glob・Grep だけ、Codex は道具を絞れないので箱（読み取り専用・ネットワークは許可リスト）と指示で守る。④ 「いまの合成」の合格・要確認・不合格の判断に使う不合格の下げない種類は `combine.HARD_RULES`（symlink・special・実行ファイル・hooks・導入フック・Tag）。

> **段 3 の実装（2026-12-02）**: `skills/sources.py`（出どころの調べ・ライブラリ・フォルダの検証）・`fetch.py` に GitHub の API の読み取り（`parse_github_url`・`resolve_commit`・`skill_folders`・`split_ref_and_path`。宛先は `api.github.com` だけ・中身は取らない）・`registry.py` に足したスキル（`state.json` の `custom`）・更新の候補（`candidates`）・`diff`・`rollback`。
> - **足したスキルは目録の項目と同じ形**（`SkillEntry(custom=True)`）。だから intake・scan・LLM・箱・精密検査・approve・file は既存の API がそのまま効く。違いは 3 つ: ① 目録の導入の道（`install`）は使えず `approve` の確認を通す ② id は SKILL.md のあるフォルダ名（目録の名前とは重ねない）③ 取り込むと SKILL.md の description を一覧へ覚える。
> - **出どころ**: GitHub の URL（リポジトリか `/tree/<ref>/<path>`。ref は足すときに commit へ直して固定）・ライブラリ（登録した集まりの木を API で読む・1 日覚える・名前はフォルダ名で、説明は取り込んでから）・手元のフォルダ（`files.service.resolve` と同じ検証・直下に SKILL.md・管理領域は不可。指紋 `local-<12桁>` を版とし、取り込む直前に変わっていないか確かめる。精密検査の対象外）。リポジトリの直下に SKILL.md があるものは取り込めない（`fetch.extract` の subpath が要る形。フォルダに入れた形だけ）。
> - **更新**: 「更新を確かめる」は押したときだけ GitHub の API で新しい commit（手元のフォルダは指紋）を見る。見つかっても入れ替えず**候補**として覚える（目録の導入の道は固定の版のまま・候補を黙って入れない）。候補の版は隔離へ取り、**前の版との差分**（足した・消した・変わったファイルと変わった行。差分の中の所見を上に）を出し、全部を検査し直し（LLM は全部読む）、許可をやり直して入れ替える（許可は引き継がない）。入れ替えても前の版を 1 つ残し、ハッシュが合えば戻せる（それより古い版は回収）。
> - **Papercraft** は目録（`catalog.EXTERNAL`）に commit 固定で載せた（導入は利用者が画面で押す）。three.js の管理領域への置き方は段 5。
> - 設計との違い: ① API は `/skills/intake/{id}` ではなく既存の `/skills/{id}/…` を広げた（足したスキルも id を持つため）。足す API は `POST /skills/custom`、調べる API は `POST /skills/sources/github|folder`・`GET /skills/libraries[/{owner}/{repo}]`。② 「部品（three.js）の更新」は段 5。

> **段 4 の実装（2026-12-02）**: `skills/delivery.py`（渡し分け）・`cli_box.Run(skills=…)`・`team_roles`（役割の `skills`）・`provider._skill_paths(only)`・画面 `SkillGrants.tsx`（導入後に範囲を編集）と Nexarch の役割の「使うスキル」（エキスパート）。API は `POST /skills/{id}/grants`（監査 `skill.grants`）。
> - **置き場**: 箱の Claude は実行ごとの `CLAUDE_CONFIG_DIR/skills/<名前>/`、箱の Codex は実行ごとの HOME の `.agents/skills/<名前>/`（公式の文書どおり）。HOME へ写してから、そのフォルダを**読み取り専用でつなぐ**（HOME 自体は書ける・実機の podman で、書き込みが断られることを確かめた）。利用者の `~/.claude`・`~/.agents` へは書かない。OpenCode は既存の `skills.paths` に、範囲に `opencode` があるものだけ。
> - **台本を渡さない許可**: `scripts/`・`bin/`・実行ビット・`#!` で始まるファイル・台本の拡張子（.py .sh .bash .ps1 .rb など）を除いた写しを `<data>/skills/delivered/<id>/<ハッシュ>/` に作り（写した直後に導入時のハッシュを照らす・写しのハッシュも持ち、使うたびに照らし直す）、OpenCode はそれを見せ、箱の CLI は HOME へ写す。ブラウザ用の `.js` は残す（Papercraft の部品）。
> - **ハッシュ**: 渡す直前に導入時のハッシュと照らし、合わなければ渡さず自動で無効（段 1 の仕組み）。箱へ写した後にも照らす。
> - **箱の Claude の守り**: frontmatter は仕様の項目だけ（hooks・allowed-tools を落とす）・`disableSkillShellExecution`・`Skill` の道具を許す。記録の無い旧い導入は範囲「OpenCode・箱の CLI・AI アシスタント／台本あり」とみなす（これまでの渡し方を変えない）。
> - **Nexarch**: 役割ごとに `skills`（null = 範囲に入っている全部・リスト = その id だけ）。チームリーダーの箱の Claude・Codex にはスキルを渡さない（読むだけの係）。OpenCode の担い手は役割の選択に従う。
> - **監査 `skill.use`**: 渡すたびに 1 件ずつ（担い手・実行 ID・スキル・台本の有無・ハッシュ・チーム／タスク）。
> - 実機（Claude Code・Codex を箱で 1 回ずつ）の結果は PR に記す。

> **段 6 の実装（2026-12-02）**: `skills/serve.py`（3 段の読み込み・守り）・`workflows/chat_tools.py`（`skill_*` の道具の定義と実行）・`addons/agent_mcp.py`（`control_deck.skill_*`）・`workflows/nodes.py`（`_with_skills`）・画面（許可の範囲に「MCP」を足した `SkillGrants.tsx`・LLM ノードの「スキル」の選択）。
> - 渡し方: AI アシスタント＝道具 3 つ（範囲に assistant があるスキルが 1 つでもあり、道具を受け付けるモデルのときだけ出す。目録は system へ入れない＝文脈を増やさない）。MCP＝同じ 3 段（範囲に mcp。相手のモデルが分からないのでクラウド扱い）。Workflow＝選んだスキルの本文だけを system の後ろへ（資料・目録・台本なし。使えない・渡せないときは黙って抜かずノードを止める）。
> - 守り: 台本は台本を渡す許可があっても出さない（目録の資料にも skill_read にも）。目録は件数＋最大 20 行（query で絞る）。手元のフォルダのスキルはクラウドのモデルへ出さない。クラウドのモデルへ返す本文・資料は content_guard を通す（照合できなければ断る）。監査 `skill.use` は本文・資料を返したときだけ（担い手・会話/実行・スキル・どの道具か）。
> - 設計との違い: ① 目録を system へ直に入れる案（小さい間）は採らず、道具だけにした（文脈を増やさない）。② MCP は既定の範囲に入れない（利用者が許可のときに選ぶ）。③ OpenCode も `control_deck` の MCP を使うので、範囲に mcp があれば同じ道具が見える（ファイルでの渡しと重なるが害は無い）。
> - 比べた案: 目録を毎回 system に入れる（スキルが増えるほど毎回の文脈が増える）／本文を会話へ自動で差し込む（無関係な回にも入る）。

> **段 7 の実装（2026-12-02）**: `skills/watch.py`（検知の記録・動いている実行の印・再検査・診断の要約・要対応の行）。要望「おかしな動きをするスキルはチェックできるようにして」。
> - **外への通信の許可はスキルごと**: `grants.egress`（名前だけ・最大 10。ワイルドカード・IP・ポートは不可）。候補は検査の `通信先（読めた分）`。許可したスキルを渡した実行だけに、**その実行専用の proxy**（`cli_box.ensure_run_egress`。`--extra`・`--run`）を起こして足す。共有の proxy・全体の `PROFILES` は変えず、既定は何も足さない。実行の終わり（cleanup）で止める。OpenCode の pod は箱の外へ直に出られる別の構え（proxy を通らない）なので、この許可の対象外。
> - **検知 4 種**（記録は `<data>/skills/watch.json`。同じ種類・同じスキルは 1 行にまとめ、宛先は `details`（回数つき）、直近の run 5 件）: ① `egress_denied`＝断った宛先と渡したスキル（専用 proxy は `run` で、共有 proxy は実行の間の時刻で）② `gate_denied`＝守る資料の関所（gateway の content_guard・skill 本文の関所）が断ったとき動いていた実行（`active.json`）のスキル。因果は断定しない ③ `integrity`＝段 1 の自動無効（この段より前の `disabled_reason` も拾う）④ `rescan_worse`＝検査の決まり（`scan/*.py` のハッシュ）が変わったら、起動時に 1 回と診断のボタンで、導入済みの外のスキルを**静的で**再検査。悪くなったら知らせ、不合格になったら自動で無効（同梱・adapter は対象外）。
> - **知らせ**: 診断の「スキル」欄（未読は常に・版や状態はエキスパート）と、ホームの要対応（`skill:<鍵>` の 1 行。「閉じる」で既読にもなる。既読のあと新しい宛先が出たとき・1 日たってまた起きたときだけ開き直す）。
> - **止め方**: 無効（既存）と、設定のスキルの欄の「外のスキルを全部止める」（確認ダイアログ・`POST /skills/kill-switch`。同梱は残る・次の実行から `delivery.resolve` が渡さない＝全部の担い手に効く）。動いている実行は既存の中断で止める。
> - 監査: `skill.block`（検知のたび）・`skill.kill_switch`・`skill.rescan`。
> - 設計との違い: 「断った宛先は denied.jsonl から引ける」だけでなく、実行の終わりに自動で結ぶ。LLM・箱での再検査はしない（静的の結果は同じ入力なら変わらず、LLM は分単位で重いため。必要なら取り込み直しで通る）。

## 12. 利用者の決定（2026-12-02）

設計の時点で尋ねた 8 点への、利用者の決定。

| # | 点 | 決定 |
|---|---|---|
| 1 | 不合格の扱い | そのままでは導入できない。結果の画面に「精密検査」ボタンを付け、**Claude か Codex（利用者が選ぶ。定額の CLI を箱の中で・API キーは使わない）**に全部の中身を読ませて改めて判定する。精密検査でも不合格なら NG で確定（上書きの口なし）。公開のスキルはクラウドへ出してよいが、守る資料（未公開の案件・特許・規格）を含むスキルは対象外（ローカルだけ）。結果・誰が押したか・どのモデルかを記録する（8.6・段 2b） |
| 2 | 要確認の既定 | 指示文と資料だけ渡し、台本は渡さない（Papercraft で台本を使うなら許可のときに選ぶ） |
| 3 | Papercraft の three.js | 管理領域へ版固定で置く。設定の画面に「更新」ボタン（新しい版を取る → 差分を検査 → 許可 → 入れ替え。自動更新なし）（3 章・7.3・段 5） |
| 4 | ライブラリの既定 | `anthropics/skills` と `obra/superpowers`。skills.sh・ClawHub は既定に入れない |
| 5 | 箱の無い担い手（ターミナルの CLI・Gemini・Grok・会話・Workflow） | 指示文と資料だけ |
| 6 | ゲートウェイを直に叩く外部クライアントへの目録の差し込み | 既定では何もしない（要るときに鍵ごとに入） |
| 7 | ローカル LLM の検査の範囲 | 取り込みのたびに全部読ませる（Papercraft で 6.8 分。Job にする） |
| 8 | 箱の所見の重さ | 単独では要確認止まり。不合格は静的か LLM の裏付けがあるとき（8.4） |

作業上の 2 点（公開のスキルの文字のファイルを一時に読んで検査した・その台本をネットワークなしの箱の中で動かした）は利用者へ伝えてあり、取り下げの指示は無い。

## 13. 採らないもの

- **`npx skills add` などの外の導入の道具を使う**: 利用者の `~/.claude`・`~/.agents` へ書く・利用状況を送る・検査が無い。置き場と渡し方は AONEXIS が持つ。
- **外の検査の道具（skill-scanner・mcp-scan）を入れる**: 4 章の理由。分類と決まりの考え方は借りる。
- **署名を条件にする**: 公開のスキルに署名はほぼ無い。commit＋ハッシュ＋出どころで固定する。
- **ふだんの検査をクラウドの LLM でする**: 手元のスキルが未公開のことがある・仕組みを 1 つに固定する。クラウドへ出すのは、不合格の公開のスキルに利用者が「精密検査」を押したときだけ（8.6）。
- **合格なら自動で導入・自動で更新**: 検査はすり抜けられる前提。許可は人がする。
- **担い手が書いたコードをスキルとして自動で保存する**: 既存の決まり（AGENTS.md「Code Mode」の「採らないもの」②）どおり。スキルは検査と許可を通ったものだけ。
- **全部の要求へ目録を差し込む**: 文脈と遅れが増える。要る担い手にだけ。

## 14. 出典

公式: [Agent Skills の仕様](https://agentskills.io/specification)・[Claude Code の skills](https://code.claude.com/docs/en/skills)・[Claude Code の plugin marketplace](https://code.claude.com/docs/en/plugin-marketplaces)・[Codex の skills](https://learn.chatgpt.com/docs/build-skills)・[OpenCode の skills](https://opencode.ai/docs/skills/)・[Gemini CLI の skills](https://geminicli.com/docs/cli/skills/)・[vercel-labs/skills の README](https://raw.githubusercontent.com/vercel-labs/skills/HEAD/README.md)・[anthropics/skills](https://github.com/anthropics/skills)・[obra/superpowers](https://github.com/obra/superpowers)・[xikhar/papercraft](https://github.com/xikhar/papercraft)・[cisco-ai-defense/skill-scanner](https://github.com/cisco-ai-defense/skill-scanner)。

報告: [Snyk ToxicSkills](https://snyk.io/blog/toxicskills-malicious-ai-agent-skills-clawhub/)・[同じ調査の技術報告（arXiv 2605.28588）](https://arxiv.org/html/2605.28588)・[Embrace The Red「Scary Agent Skills」](https://embracethered.com/blog/posts/2026/scary-agent-skills)・[CSA「Agent Context Poisoning: SKILL.md」](https://labs.cloudsecurityalliance.org/research/csa-research-note-skill-md-agent-context-poisoning-20260506)。CSA の SkillCloak（検査のすり抜け）の文書は PDF を読み取れず、内容は確かめていない。

確かめていないこと: Codex の導入している版が上の置き場のスキルを読むか（段 4 の実機は Claude Code だけ目録に出ることを確認。Codex は出力の確認を取り損ねた）／Grok の CLI のスキルの置き場（文書を見つけていない）／Gemini CLI の後継（Antigravity CLI）の置き場。
