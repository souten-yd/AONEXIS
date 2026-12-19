# コンパニオン機器（M5Stack StopWatch）の設計

状態: 2026-12-05 第 1 版（サーバーの口とファームウェア。実機への書き込み・実機での動作確認は未実施）。
依頼（2026-12-05 利用者）: 「ControlDeck のコンパニオンを作って、M5 StopWatch にインストールできるか。AI アシスタントを直感的に操作できるように。音声入力や TTS を使えるなら使えるように」。


**ファームウェアは 2026-12-05 に別のリポジトリ [souten-yd/ControlDeckWatchCompanion](https://github.com/souten-yd/ControlDeckWatchCompanion)（非公開）へ履歴ごと移した（利用者の指示）。このリポジトリはサーバーの口（`backend/app/companion/`）だけを持つ。下の「ファームウェア」の節の `devices/m5-stopwatch` は、そのリポジトリの最上位に読み替える。機器の画面・操作の設計の正本もそちら（`docs/design.md`）。**

## 1. 機器（公式・M5Unified の資料で確認した事実）

- StopWatch（C152）: ESP32-S3R8（16MB フラッシュ・8MB PSRAM・Wi-Fi 2.4GHz）、1.75 インチ丸型 AMOLED 466×466（CO5300・QSPI）、タッチ CST820B、MEMS マイク＋ES8311、スピーカー 1W（AW8737A）、BMI270、RX8130CE（RTC）、振動モーター、ボタン 2 つ＋電源、電池 450mAh（M5PM1）。出典: https://docs.m5stack.com/en/core/StopWatch
- 公式の PlatformIO 設定（`platform = espressif32 @ 6.12.0`・`board = esp32s3box`・`default_16MB.csv`・`qio_opi`）を `platformio.ini` に合わせた。
- **M5Unified 0.3.1・M5GFX 0.3.1 が StopWatch（`board_M5StopWatch`）に対応**している（ライブラリのソースで確認）: ボタン（A=GPIO2・B=GPIO1）、マイク（I2S: MCK18・BCK17・WS15・DIN16、ES8311 の初期化つき）、スピーカー（DOUT21・AW8737A の制御つき）、振動（`M5.Power.setVibration`）、RTC、M5IOE1（表示の電源）・M5PM1（電池）。ピンはライブラリが持つので、ファームは `M5.Mic`・`M5.Speaker` を使うだけ。
- 日本語: M5GFX の `fonts::lgfxJapanGothicP_24/28`（JIS 第 1・第 2 水準）を使う。

## 2. 全体

```
StopWatch ──(Wi-Fi・必要なときだけ)── ControlDeck /api/v1/companion/device/*
  録音(16kHz PCM) ─ POST /talk ─► ASR(既存・日英自動) ─► アシスタントの会話の本体(手元の LLM・道具つき) ─► 返事の文
  ◄ 返事の文＋区切りの数 ─ GET /turns/{id}/speech/{n} ─► TTS(既存 Supertonic)→ 24kHz PCM を区切りごと
  GET /status(要対応の数・実行中・最後の返事・時刻) / GET /history
```

### 2.1 組み付けと鍵

1. 利用者が Settings › コンパニオン機器（/settings/companion。2026-12-07 にアカウントから分けた）で「組み付けの番号を出す」→ 6 桁（10 分・1 回）。
2. 機器の設定ページ（機器のアクセスポイント）に番号を入れる → 機器が `POST /companion/device/pair` → 鍵 `cdk_…` を 1 度だけ受け取り NVS に保存。
3. 鍵: 期限 90 日・取り消し可（画面の「取り消す」）。DB には sha256 だけ。1 人 5 台まで。
4. 総当たりの防止: 番号の誤り 5 回で、組み付け全体を 10 分止める（番号は誰が出したか分からないので全体で数える）。IP ごとの回数制限も併用。
5. 監査（機器ごと）: `companion.code.issue`・`companion.pair`（成功・失敗）・`companion.revoke`・`companion.talk`（長さだけ。話した内容は入れない。内容は会話に残る）。

### 2.2 守り

| 守り | 実装 |
|---|---|
| 機器の鍵で触れる範囲 | `/companion/device/*` だけ（Noesis のニュース・地図の 4 本を含む）。他の API は Cookie のセッションしか見ないので 401（試験で確認）。機器側の口は CSRF の対象外（Bearer で Cookie を読まない）、画面側の口（番号・一覧・取り消し）は対象のまま |
| 守る資料 | **変更（2026-12-05 利用者「AIアシスタントと同等のきのうをもたせたい」）**: 機器の会話はアシスタントの会話の本体（`chat_persist._start_send` → `_run_chat_job`）をそのまま使う。道具（Web 検索・ページ取得・ナレッジ・OpenCode への引き継ぎ）の配り方・守る資料の判定（公開範囲では守る資料を返さない・読めば自動で秘密）・記憶・出典は画面と同じ。機器専用の道具の表で狭めず、機器だけ緩めもしない |
| クラウド | 既定は `security/offline.local_target` のローカルの LLM。機器ごとに「使う LLM」を選べる（10 章）。選べるのは画面のモデルの札と同じ一覧だけで、秘密の会話ではクラウドを選んでいても手元に落とす |
| 秘密の会話 | **変更（2026-12-05 利用者「ウォッチコンパニオンは秘密情報を渡していい。ローカル、私が使うだけなので」）**: 秘密の印が付いた機器の会話も機器へ返し、続けてよい（履歴も LLM の文脈に使う）。行き先は変わらず `offline.local_target` でローカルの LLM だけ（クラウドへは出ない・機器から変えられない）。秘密の会話の扱いはアシスタントと同じ（Web の道具を渡さず通信の直前で止める・OpenCode へ引き継がない）。守る資料の扱いは判定シートの決まりのまま（機器は専用の道を持たない） |
| 他の会話 | 機器は自分の会話の、機器が話した分の発言だけを履歴にする（持ち主が PC から足した発言は使わない） |
| 録音 | ディスクへ残さない（ASR の一時フォルダは処理後に消える）。30 秒まで・1 分 12 回まで |
| 持ち主の権限 | `workflows.run` を失う・無効にすると機器も使えない |

### 2.3 機器の会話（アシスタントと同等・2026-12-05 改定）

機器ごとに 1 つの会話を作る（タイトル「機器: <名前>」。持ち主の会話一覧に出る＝**アシスタントの画面で同じ会話を読める・続けられる**）。発言は `talk.send` がアシスタントの送信と同じ `_start_send`（`SendBody(mode="chat", mode_choice="auto")`。画面の自動と同じ）へ渡す。違いは入り口が機器なことと、行き先が `offline.local_target`（手元の LLM）なことだけ。システムの指示は「声で読まれる短い返事・Markdown なし」。思考は切る。

**Web 検索（天気など）**: 「自動」の会話はモデルが要ると判断したときに `web_search`・`read_page` を呼ぶ（アシスタントと同じ。今日の日付の指示つき）。試験 `test_companion_assistant_path.py` が、模擬の LLM に天気を聞くと web_search が呼ばれることを確かめる。

**秘密の会話**: アシスタントの既存の守りがそのまま効く。秘密の印の会話は `confidential_scope` の中で動き、Web 検索・ページ取得・OpenCode への引き継ぎは**道具として渡されず**、通信の直前の `ensure_external_allowed` も止める（「秘密の会話では Web を使わない」。機器だけ緩めない）。検索語に秘密の文が混ざる道そのものが無い。

#### 承認（書く・消す・送る操作）

承認の要る操作はアシスタントの既存の仕組み（OpenCode の許可。`permission.asked` → 回答メッセージの `meta.permissions` が `pending`）に従う。機器では勝手に実行せず、音声の聞き違いを避けて確かめる。

```
機器 ─ 発話 ─► POST /device/talk ─► アシスタント本体 ─► OpenCode が許可を求める（pending）
機器 ◄ {state:"approval", reply:"…をしようとしています。実行してよいですか。はい、か、いいえで答えてください", approval:{id,message_id,text}}
      （同じ待ちがアシスタントの画面にも出る。status.unread.approval にも出る）
  ├ 発話「はい」「いいえ」だけ ─► talk.turn が承認の答えとして扱う（文が混ざる「はい、でも…」は承認にしない）
  └ 機器のボタン ─► POST /device/approve {id, decision: yes|no}
        ─► chat_persist.reply_opencode_permission（画面の許可の答えと同じ本体。今回だけ／拒否。「常に」は機器から選べない）
        ─► 続きを最大 40 秒待ち、返事（または受け付け）を返す
```

承認の `id` が今の待ちと違えば 409（古い画面の押し間違い・二重の承認を拒む）。承認の無い間の「はい」は普通の発言。**今の版（0.3.1）でも、返事の文に承認の問いが入っているので、声で「はい／いいえ」と答えれば承認できる**（画面のボタンは次の版）。

#### 時間（時計は 65 秒で切れる）

`talk.WAIT_SECONDS`（40 秒）まで会話の回答の完了を待つ。終われば短い返事（読み上げは 200 字まで・長ければ「続きはアシスタントの画面で読めます」）。終わらなければ `{state:"accepted", reply:"受け付けました。終わったら知らせます。"}` を返し、仕事は裏で最後まで続く（アシスタントのジョブ）。結果は会話の履歴に残る（機器の `/device/history`・アシスタントの画面）。道具の回数での打ち切りはしない。
知らせる道: `GET /device/status` の `unread` = `{ready, pending, approval}`（`pending_message_id` は機器ごとに 1 つ・DB）。`ready` なら `POST /device/result` で短い返事と読み上げの区切りを取り出し、取り出したら印が消える。続けて話すと、裏の仕事が終わるまでは二重に送らず「まだ続いています」。

#### 機器の版ごとにできること

| | 0.3.1（今） | 次の版で足すこと |
|---|---|---|
| 天気など Web・ナレッジ | できる（サーバーだけの変更） | － |
| 承認 | 声の「はい／いいえ」でできる（返事の文に問いが入る） | `approval` が来たら画面に「はい／いいえ」を出し、ボタンで `POST /device/approve` |
| 長い仕事 | 「受け付けました」と読み上げて終わる。結果は履歴・アシスタントの画面で読める | `status.unread.ready` を見て通知（振動・点灯）→ `POST /device/result` を読み上げ。`unread.approval` があれば承認の画面 |

### 2.4 読み上げ

返事を文の区切り（60 字程度）に分け、`GET /turns/{id}/speech/{n}` が区切りごとに TTS して 24 kHz・16 bit・モノラルの生 PCM を返す。次の区切りはサーバーが先に合成する。機器は 1 つ目を鳴らしながら次を取る。TTS が未導入なら文字だけ。

## 3. ファームウェア（ControlDeckWatchCompanion。旧 `devices/m5-stopwatch/`）

- 待ち受け: 時刻・日付・要対応の数と最上位の題・実行中の仕事・接続の状態・電池（縁の弧）。
- **押して話す**: A ボタンを押している間、または画面の長押しの間録音（20 秒まで。音の大きさの帯を出す）→ 離すと送る → 「考えています」→ 返事を表示（振動）→ 読み上げ。
- 返事の表示: 丸い画面の弦の幅に合わせて折り返した大きめの文字（28px）。画面のスワイプ（上下: ページ、左右: 前後の発言）・B ボタン・タップでページ送り。最後のページの次で待ち受けへ。履歴は直近 8 件（起動時にサーバーから取る）。
- 読み上げの途中: B・タップで止める、A を押すとそのまま話し直せる。
- 設定: 初回と、待ち受けで **B ボタンを 3 秒長押し**（起動時に B を押していても入る）。機器がアクセスポイント（`ControlDeck-XXXX`、パスワードは画面に出る毎回ランダムの 8 文字）になり、スマホで開いたページに Wi-Fi の名前とパスワード・ControlDeck の住所・組み付けの番号・機器の名前・音量を**利用者が自分で入れる**。Wi-Fi のパスワードはファームにも開発側にも無い。鍵は NVS。「鍵を消す」もある。
- 電池: 待ち受けは 12 秒で暗く、45 秒で画面を消し CPU 80MHz。Wi-Fi は話す・状態の更新（起こしたとき、5 分に 1 回まで）のときだけ入れ、使い終わって 15 秒で切る。時計は RTC（UTC）と、状態の応答の時刻で合わせる（NTP なし）。

## 4. 書き込み（司令塔用）

```
cd devices/m5-stopwatch
pio run -e m5-stopwatch                 # ビルド（.pio/build/m5-stopwatch/firmware.bin）
# 書き込む前に、元の内容の写しを取る（フラッシュ 16MB 全体）:
esptool.py --chip esp32s3 -p /dev/ttyACM0 read_flash 0 0x1000000 stopwatch-original-16MB.bin
pio run -e m5-stopwatch -t upload --upload-port /dev/ttyACM0
```

元に戻す: `esptool.py --chip esp32s3 -p /dev/ttyACM0 write_flash 0 stopwatch-original-16MB.bin`（取った写しをオフセット 0 から全体を書く）。M5Stack 公式の Easyloader（https://docs.m5stack.com/en/core/StopWatch の Easyloader）で工場ファームを入れ直す手もある。USB-Serial/JTAG で書き込めない状態になったら、ボタンを押しながら USB を挿してダウンロードモードに入る（公式の手順）。

## 5. 取得した外部の物（版を固定・利用者の許可 2026-12-05）

| 名前 | 版 | 出どころ | 理由 |
|---|---|---|---|
| PlatformIO Core | 6.2.0（PyPI） | https://pypi.org/project/platformio/ | ビルドの道具（作業場の外の一時 venv） |
| platform espressif32 | 6.12.0 | PlatformIO 公式レジストリ（公式の StopWatch 設定と同じ版） | Arduino ESP32 のビルド |
| m5stack/M5Unified | 0.3.1 | PlatformIO 公式レジストリ（github.com/m5stack/M5Unified） | StopWatch 対応（ボタン・マイク・スピーカー・振動・RTC） |
| m5stack/M5GFX | 0.3.1 | 同（github.com/m5stack/M5GFX） | CO5300 の画面・日本語フォント |
| bblanchon/ArduinoJson | 7.4.2 | PlatformIO 公式レジストリ | 応答の JSON |

## 6. 未対応・限界

- OTA は実機で未確認（サーバーの口・ビルドのみ）。巻き戻しの実機試験は未実施。
- **実機で未確認**: 画面の見え方・A/B ボタンがどちらの物理ボタンか・マイクの音量・スピーカーの音量と音質・振動の強さ・電池の持ち。コンパイルが通っただけ。
- https は証明書を確かめない（`setInsecure`）。http も含め、鍵は LAN の中を平文か未検証の TLS で流れる。家の LAN の中だけで使う前提。固定（ピン留め）は今後。
- 待ち受けの消費電力: ライトスリープ・ボタンでの起床・ウェイクワード・常時表示は未対応。
- 読み上げはサーバーで合成するので、返事の後に数秒の間がある。区切りごとに先読みして短くしている。
- 認識の言語は ASR の設定（日英自動）に従う。機器から設定は変えられない。
- 画面の表示の自動試験なし（ホストでの描画の試験は未作成）。サーバー側の口の試験（`test_companion.py`・`test_companion_noesis.py`）のみ。

## 7. ファームウェアの更新（OTA。2026-12-05 追加）

### 7.1 置き場（決定: data の下）
`data/companion/firmware/m5-stopwatch.bin` と `.json`（版・sha256・大きさ・登録時刻）。**Release の資産にはしない**: ビルドはこの PC（PlatformIO）で行い、GitHub を通さず管理者が載せるだけでよく、本体の更新・取り込みに左右されないため。登録は管理者（`settings.manage`）の `PUT /api/v1/companion/firmware?version=0.2.0`（`firmware.bin` をそのまま本文に）。ESP32 のアプリ（先頭 0xE9）・64KiB〜4MiB・版は 1.2.3 の形・今より古い版は拒否。監査 `companion.firmware.publish`。
```
curl -sS -X PUT -H "X-Requested-With: ControlDeck" -H "Content-Type: application/octet-stream" --cookie <ログイン> \
  --data-binary @devices/m5-stopwatch/.pio/build/m5-stopwatch/firmware.bin "http://localhost:8765/api/v1/companion/firmware?version=0.2.0"
```
ファームの版は `platformio.ini` の `-DFW_VERSION="x.y.z"`（上げたらビルドして登録する）。

### 7.2 流れ
1. 機器は ControlDeck を呼ぶたびに `X-Firmware: <版>` を名乗る → ControlDeck が機器ごとに控える（画面の「今の版」）。
2. `GET /device/status` の `firmware`（無ければ新しい版なし）: `{version, size, sha256, force}`。`force` は画面の「更新する」が押されている印。
3. 機器は起きたとき・状態の更新のとき（5 分に 1 回まで）に受け取り、条件を満たせば更新する。条件: 充電中、または電池 50% 以上（`force` のときは 20% 以上か充電中）。
4. `GET /device/firmware/bin`（機器の鍵・監査 `companion.firmware.download`）を取りながら、**いま動いている面ではない ota の空き面**へ `Update` で書き、同時に sha256 を数える。大きさ・sha256 が知らせた値と違えば `Update.abort()`（切り替えない）。合えば `Update.end()` が次の起動の面を切り替え、再起動する。
5. 新しい面は「確認待ち」（`ESP_OTA_IMG_PENDING_VERIFY`）で起動する。ControlDeck と話せた（状態の取得が成功）か、60 秒落ちずに動いたら `esp_ota_mark_app_valid_cancel_rollback()` で正常にする。
6. 画面（Settings › コンパニオン機器）に「ファーム 今の版・新しい版」と「更新する」（`POST /companion/devices/{id}/update`。次に機器が起きたとき `force` で入る）。機器が新しい版を名乗ったら要求は消える。

### 7.3 失敗したとき
| 失敗 | 結果 |
|---|---|
| 取得が途中で切れた・書き込み失敗・sha256 不一致 | 切り替えない（いまの面のまま）。画面に「更新に失敗しました: 理由」。同じ版は再起動か「更新する」まで繰り返さない |
| 新しい版が起動してすぐクラッシュ・ウォッチドッグ・電源断 | 正常の印が無いので、**ブートローダーが前の面へ戻す**（`CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE` はこの核のビルド済みブートローダー qio_opi で有効なのを確認済み。Arduino の既定の「起動直後に正常」を `verifyRollbackLater()` で止めた） |
| 起動はするが ControlDeck と話せない（Wi-Fi 圏外など） | 60 秒動けば正常にする（巻き戻さない）。話せない原因は版ではなく環境のことが多いため。設定ページ（B 長押し）は使える |
| 書き込み中に電源を失う | 空き面だけを書いているので、いまの面は無事（切り替え前） |
| 巻き戻らないほど壊れた版を配った | ControlDeck に直した版を（より新しい版番号で）登録する。機器が動けなければ USB で書く（4 章） |

初回（OTA を含む版）は USB で書く（司令塔）。パーティションは `default_16MB.csv`（app0・app1 が各 6.5MB・otadata あり）で、現行の機器と同じ。

### 7.4 今回直した不具合
`/device/talk` の `HTTPClient::setTimeout(120000)` は 16 ビットで 54464ms に丸められていた。上限の 65000ms に明示。返事に 65 秒以上かかると機器側が切れる（サーバーは処理を続け会話には残る）。

## 8. 診断と画面の写し（2026-12-05 追加）

利用者「私がいちいち画面を見なくてもいいように診断機能みたいなのを入れて Wi-Fi でデータ取れるように」。

### 8.1 診断の送り
- 機器は**状態の更新のついで**（同じ起床・同じ接続。追加の起床は増やさない）に `POST /device/diag`（機器の鍵）で JSON を送る。サーバーは知っている項目だけ残し（`diag._KEYS`）、文字は 160 字・1 件 8KiB までに切る。話した内容・Wi-Fi のパスワード・鍵は項目に無い。
- 項目: `fw`・`uptime_s`・`reset`（前回のリセットの理由: poweron / software / panic / int_wdt / task_wdt / wdt / brownout …）・`panic`（パニックなら coredump の要約: 落ちたタスク・pc・バックトレース 12 件。送れたら coredump を消す）・`battery`（mv・pct・charging）・`wifi`（rssi・connect_s＝つながるまでの秒・fail＝失敗の回数）・`mem`（heap・heap_min・psram）・`screen`（on・dim・mode）・`rec`（最後の録音の長さ ms・ピーク・送信の成否）・`play`（最後の読み上げの成否・取れた区切り／全体）・`errors`（直近 50 件のリングバッファ。起動してからの秒と 80 字の文）・`ota`（none / downloading / installed / failed ＋版・確認待ちか）。
- 置き場: `data/companion/diag/<機器 id>.json`（機器ごとに直近 50 件。1 件 8KiB 以下＝最大でも約 400KB。古いものから捨てる）。
- 限界: エラーの記録は RAM なので再起動で消える（直前のリセットの理由と coredump の要約は残る）。coredump は `default_16MB.csv` の coredump 領域（64KB）に入る分だけ。

### 8.2 画面の写し
- 調べた結果: CO5300 の QSPI は書き込み専用の想定で、`readRect` で画面から読み戻す道は使わない。代わりに、**この版の UI は画面を必ずスプライト `cv`（466×466・PSRAM）へ描いてから `pushSprite` する作り**なので、今の画面は常に `cv` に残っている。写しはその `cv` を半分（233×233）に縮めて `createPng` で PNG にする（UI は黒地が多く数 KB〜数十 KB）。作りを寄せる必要は無かった。
- 流れ: 管理者が画面の「画面を撮る」（`POST /companion/devices/{id}/screenshot`）→ 印が付く → 機器が次に状態を更新したとき `status.shot_requested: true` を見て、画面を出した後に `POST /device/screenshot`（頼まれていなければ 409 で受けない）→ `data/companion/shots/<id>.png`（最新の 1 枚だけ）。
- 秘密の会話を表示中でも写る。写しの行き先は ControlDeck の `data` の中だけで、取れるのは管理者の Cookie の API（`GET /companion/devices/{id}/screenshot`・`no-store`）だけ。外へ出す道は作っていない。

### 8.3 読み口（1 つに集約）
- 読む関数は `app/companion/diag.py` の `read_device(device_id, limit)` **1 つ**。管理者の API（`GET /companion/devices/{id}/diag?limit=N`）・Settings の「詳細」（電池・Wi-Fi・メモリ・稼働・最後のエラー・OTA・写し）・司令塔（本番の venv の中から `from app.companion import diag; diag.read_device("<id>")`）がこの 1 つを使う。返す形: `summary`（最新の要約）・`reports`（古い順）・`screenshot`（大きさ・撮った時刻）・`shot_requested`。
- 画像は `diag.shot_path(<id>)` のファイルをそのまま読む。
- 権限: 診断・写しの API は `settings.manage`（管理者）。機器の鍵では読めない（試験で 401）。

### 8.4 未検証
実機での `createPng`・`pushRotateZoom` の縮小の見え方・PNG の大きさ、coredump の要約の取得、電池の電圧の値は実機でしか確かめられない（コンパイルのみ）。

## 9. Noesis のニュースと知識の地図（2026-12-05 追加・ファーム 0.4.0）

利用者「Noesis のニュースとか、地図とか見られない？」→「地図は知識の地図のこと。ノイシスの」。

### 9.1 サーバー（`companion/news.py`・`companion/kgmap.py`。口は router の末尾）

通信の道は新しく作らない。News の画面と同じ `news/noesis_view`（`hub_route.read`。ルートマップ `ext-news-hub-link`）で**読むだけ**。どの要求も `confidential=false`、非公開の行・辺は落とす（機器は秘密の会話も可だが、Noesis の資料の区分は既存どおり）。LLM・クラウドへは渡さない。

| 口（機器の鍵） | 返すもの |
|---|---|
| `GET /device/news?limit=8` | 主なニュース `{"items":[{id, headline, source, when, summary, field, things[]}]}`。今週の流れ（`/station`）のカードを、分野の 1 枚目ずつ → 2 枚目ずつの順に並べる（記事 id の無いカードは除く） |
| `GET /device/news/{id}/speech?n=0` | 見出し＋要約（180 字まで）を区切りごとに合成した生 PCM（s16le・24 kHz）。`X-Chunks` が総数。合成は機器の会話と同じ `talk.synthesize_pcm` |
| `GET /device/kgmap?entity=<名前か id>` | 中心の物とその近い隣（最大 12。確かさ×根拠の数の順）を **466×466 の PNG**。`entity` を省くと今日のニュースで目立つ物（今週の流れのカードに付く物のうち出現回数が最多。無ければ `/graph/seeds` の先頭）。`X-Center-Id` が中心の id |
| `GET /device/kgmap/neighbors?entity=<id>` | 地図に出ている隣 `{"center", "neighbors":[{id,name,type,rel,rel_label}]}`（機器が次の物へ移る用。PNG と同じ計算を 2 分覚えるので Noesis へは 1 回） |

Noesis に届かない・つながっていない・古い Noesis は **503**（`detail` に理由。機器がそのまま画面に出す）。名前が見つからなければ 404。1 台 1 分 40 回まで。

描画は venv の Pillow と手元の日本語フォント（Noto Sans CJK。無ければ 503）。外から取得しない。黒地・円の内側（半径 226）に収め、線の色は Noesis の `REL_COLOR`（`frontend/src/api/kg.ts`）、点の色は物の種類（News の画面の `THING_COLOR_DARK`）、中心は大きく名前を白で。隣はだ円に並べ（左右の隣は中心寄り・上下の隣は遠く）、文字は自分の点の外側へ（右半分は左寄せ・左半分は右寄せ・真上下は中央）、黒の縁取り（3px）つき。長い名前は 2 行まで折り返し、ほかの文字と重なれば縦にずらし、円の縁から 12px 内側に収める。線は点の手前で止める。中心の名前は点の下に半透明の黒い下地つき。

### 9.2 ファーム（`main.cpp`・`net.cpp`）

| 操作 | 結果 |
|---|---|
| 待ち受けで**左へスワイプ** | ニュース（一覧は 5 分覚える）。見出しは白・要約は薄い字。下に出所と時刻 |
| ニュースで左右のスワイプ | 次・前のニュース |
| ニュースでタップ | 要約を読み上げる（B・タップで止める・A で話し直し）。長い要約は上下スワイプでページ送り |
| ニュースで B / 先頭ページで下へスワイプ | 待ち受けへ |
| 待ち受けで**右へスワイプ** | 知識の地図（今日目立つ物が中心） |
| 地図でタップ | 隣の一覧（6 件ずつ。上下スワイプでページ） |
| 一覧で行をタップ | その物を中心に地図を描き直す。見出しをタップ・B で地図へ戻る |
| 地図で B / 下へスワイプ | 待ち受けへ |

**承認と裏の仕事（#984 の機器側）**

| 操作・表示 | 結果 |
|---|---|
| 返事の `state` が `approval` | 「確認してください」と問いを出し、大きな「いいえ」（左・赤）「はい」（右・緑）。タップで `POST /device/approve {id, decision}` を呼び、返事（talk と同じ形）を読み上げまで続ける。画面の B で決めずに閉じる（待ちは待ち受けに残る）。声の「はい／いいえ」（A で話す）も使える |
| 返事の `state` が `accepted` | 「受け付けました」を読み上げて終わる。結果待ちのあいだは状態を 30 秒ごとに見る（待ちが無ければ従来の 5 分）。30 秒ごとの確認は知らせの有無だけ（診断・更新・履歴は通常の更新で） |
| 状態の `unread.approval` が来た | 画面を点けて振動し、承認の画面を開く（同じ id は 1 回だけ知らせる）。閉じても待ち受けに「承認待ち・タップで開く」 |
| 状態の `unread.ready` が来た | 画面を点けて振動し、待ち受けに「結果があります・タップで読む」。タップで `POST /device/result` を読み上げる |

A ボタン・画面の長押しの「押して話す」はどの画面でも変わらない（画面の切り替えより先に判定する）。40 秒操作が無ければ待ち受けへ戻る。地図の PNG（最大 200KB）と読み上げの区切りは PSRAM へ小分けに読む（既存の `getBody`。読み上げの区切りの取得も同じ関数へ集約）。PNG は M5GFX の `drawPng`。

### 9.2.1 設定アプリ（ファーム 0.4.1）

利用者「ボタン同時押しで設定アプリに行けるとか、そういう機能をつけてほしい」。**ファームだけ**の変更（サーバーの口は増やさない）。

入り方: **A と B を同時に 1 秒押し続ける**（どの画面からでも。話している最中は入らない）。A を押した瞬間に B も押されている、または 150ms 以内に B が来れば同時押しとみなし、1 秒未満で離せば何も起きない（話し始めにもならない）。出方: B、または下の「戻る」、先頭ページで下スワイプ。60 秒操作が無ければ待ち受けへ戻る。

| 項目（縦の一覧・上下スワイプで 2 ページ・タップで選ぶ） | 動き |
|---|---|
| 情報 | 版・名前・IP・Wi-Fi の名前と電波（dBm）・電池（% と V・充電中）・ControlDeck の住所・稼働時間。タップか B で戻る |
| 更新を確かめる | 今すぐ状態を取り、新しい版があれば既存の更新の流れで入れる（電池の条件は既存のとおり。足りなければ理由を出す）。最新なら「最新です」 |
| 明るさ n/5 | タップで 1 段ずつ（30/60/100/140/200）。すぐ反映して保存 |
| 音量 n/5 | タップで 1 段ずつ（40/90/140/200/255）。短い音で確かめられる。保存 |
| 暗くなる n 秒 | タップで 5/12/30/60/120 秒。画面を消すのは +33 秒後（既定 12 秒→45 秒の比）。保存 |
| Wi-Fi をやり直す | 既存の設定ページ（機器のアクセスポイント）を起動 |
| ペアリングをやり直す | 確認の画面（はい／いいえ）の後、鍵を消して設定ページで番号を入れ直す |
| 診断を今すぐ送る | `POST /device/diag`（状態の更新を待たない） |
| 画面の写しを送る | `POST /device/screenshot`。**ControlDeck が頼んでいるときだけ受け取る**（サーバーは頼まれていないと 409）ので、画面の「画面の写し」を頼んだあとに使う。頼まれていなければ理由を出す |
| 再起動 | 確認の画面の後に再起動 |

保存（NVS `cdcomp`。既存のキーは変えず足しただけ）: `bri`（明るさ 1〜5・既定 4）・`vol`（既存。音量 0〜255）・`dim`（暗くなるまでの秒・既定 12）・`slp`（画面を消すまでの秒・既定 45）。待ち受けの下に「A+B 長押しで設定」の案内を出す。

### 9.3 未検証

- 承認・結果の知らせの実機での確認（ボタンの押しやすさ・振動・30 秒の見張りの電池への影響）。
- 実機での見え方（文字の大きさ・スワイプの反応・PNG の描画時間・メモリ）。ビルドだけ通した。
- 実 Noesis での確認（本番は呼んでいない。模擬のみ）。

## 10. 機器ごとの使う LLM（2026-12-05 追加・ファーム 0.4.3）

利用者「ウォッチで使う LLM をいろいろ選べるようにして（OpenRouter・ローカル LLM など）。ウォッチで使う設定はウォッチだけの設定で、ControlDeck などは元の設定を維持」。

- 保存: `companion_devices.model`（空＝既定＝手元の LLM の自動）。ControlDeck 全体・アシスタントの既定・他の機器は変えない。
- 一覧（`companion/llm.choices`）: 画面のモデルの札と同じ部品（`workflows/router.build_model_choices`）から、チャットに使えるものだけ。手元の LLM 各種と、外部送信を許可して登録済みのクラウド（OpenRouter など。費用の上限・データの扱いはゲートウェイが送る直前に判定＝アシスタントと同じ）。Claude の API・OpenCode（Zen）は入れない（定額の CLI・API キーを作らない決まり）。`where` は local / cloud。
- 口: 機器 `GET /device/models`（一覧と今の選択）・`PUT /device/model`（一覧にあるものだけ・無ければ 422・空で既定）、`GET /device/status` の `model`。画面（持ち主）`GET /companion/models`・`PUT /companion/devices/{id}/model`。変更は監査 `companion.model.set`（from/to/by）。
- 守り（機器だけ緩めない）: 秘密の会話ではクラウドを選んでいても手元に落とし、返事の頭に「この会話は手元のモデルで答えます。」。守る資料（規格・非公開の特許）はクラウドのモデルの検索から外れ（consumer=cloud）、読んだ会話は自動で秘密になり次の発話から手元。選んだモデルが使えない・答える途中で失敗したときは手元で答え直し「選んだモデルが使えないので、手元のモデルで答えます。」。裏で続く（受け付けました）場合の一言は付けるが、後から取り出す結果には付かない。
- 管理画面: 設定 › コンパニオン機器の各行に「使う LLM（この機器だけ）」の選択（クラウドは「外へ出ます」と表示）。
- ファーム 0.4.3: 設定アプリに「使う LLM」。丸い画面の一覧（手元／クラウドを小さく表示・今の選択に印）から選び PUT。待ち受けに今のモデルの短い名前を小さく出す。
- 未検証: 実機・実 OpenRouter（試験は模擬）。上限に達したときの実際の失敗の形（失敗は手元へ落とす一般処理で受ける）。

## 11. 機器ごとの読み上げの声と速さ（2026-12-05 追加・ファーム 0.4.4）

利用者「Supertonic3 のボイス設定もウォッチから変えられるようにして」（ウォッチで使う設定はウォッチだけ。ControlDeck などは元の設定を維持）。

- 保存: `companion_devices.voice`（声の id。空＝既定）・`speech_rate`（0＝既定）。ControlDeck 全体の TTS 設定（`speech-engines.json`）・アシスタントの読み上げ・他の機器は変えない。
- 一覧（`companion/voice.py`）: Models の TTS と同じ部品（`speech/settings.TTS_VOICES` = F1〜F5・M1〜M5、`SPEED_RANGE` = 0.7〜2.0）。先頭（id 空）は全体の既定の声。速さの段は 0.85・0.95・1.05・1.25・1.5（時計の「速さ n/5」）。品質（steps）・読む言語は全体のまま（機器では変えない）。
- 口: 機器 `GET /device/voices`（声・速さの範囲と段・今の選択）・`PUT /device/voice`（声と速さ。省いた方は変えない・一覧に無い声と範囲外の速さは 422・空/0 で既定）・`POST /device/voice/sample`（保存せず、選ぶ前の声で試しの文「この声で話します。」を生 PCM s16le・24 kHz で。省いた方は今の選択。毎分 20 回まで）、`GET /device/status` の `voice`。画面（持ち主）`GET /companion/voices`・`PUT /companion/devices/{id}/voice`、試聴は既存の `POST /speech/tts`。変更は監査 `companion.voice.set`（from/to/by）。
- 合成（`talk.synthesize_pcm(text, device_id)`）: 機器の返事・ニュースの読み上げは機器の声・速さ。声が今の一覧に無い・合成に失敗したときは全体の既定の声・速さで合成し直して止めない（既定でも失敗すれば今まで通り 502）。
- 管理画面: 設定 › コンパニオン機器の各行に「読み上げの声（この機器だけ）」「速さ」の選択と「試聴」。
- ファーム 0.4.4: 設定アプリの 2 ページ目に「読み上げの声」（丸い画面の一覧 → 試しの文 → これにする／戻る → PUT）と「速さ n/5」。
- 未検証: 実機・実際の Supertonic の声の聞こえ方（試験は模擬）。

## 12. アプリの目録とランチャー（2026-12-05 追加）

### 常駐 M5OS 用の目録（任意の ELF）

正式 Release の `manifest.json` に `"elf":{"stopwatch":{"file":"companion-stopwatch.elf","size":...,"sha256":"..."},"cores3":{...}}` を加えられる。登録済み GitHub リポジトリの同じ公開 Release の資産だけを取り込む。ファイル名と 4 MiB 上限、全長、manifest の SHA-256（GitHub の digest もあれば両方）、Xtensa ELF32 と実行入口、ELF の読み込み領域にある機種印 `M5OS-APP:1|<id>|<board>|` を検査する。互換性のため旧 bin と別置きし、ELF 配信では埋め込んだ素材を使う（従来の共有素材 ZIP と混在させない）。

- manifest（上の段か機種ごとの段）の `stack`（4096〜131072 の 1024 の倍数）と `save`（`{"sync":bool,"exclude":[NVS の鍵 15 字まで・32 件まで]}`、M5BootLoader docs/savesync.md）は、icon・color と同じく形を確かめて目録の `apps[]` の直下に出す。M5OS は目録から入れる・その場で起動するとき、置き場の app.json と同じスタックとセーブの同期で動かす。
- 従来ランチャーは従来どおり `/device/apps?board=<機種>`（board 省略時は StopWatch）。本物の bin がある行だけ。M5OS 0.5.3 はこの要求を使うため、同じ版・同じ機種の ELF があれば `elf:{url,size,sha256}` を追加する。
- M5OS 対応版の `/device/apps?board=<機種>&kind=m5os` は同じ機種の ELF がある行だけ返す。ELF だけの行から bin を合成しない。機器は自身の鍵で `/device/apps/<id>/elf?board=<機種>&sha256=<sha>` から受け取り、保存と起動の前にも照合する。
- 現行 OS の正式経路は Wi-Fi 受信 → CoreS3 の SD（または内蔵 FAT）／StopWatch の内蔵 FAT に保存 → 起動。保存しない Wi-Fi 起動はここでは提供しない。

設計: ControlDeckWatchCompanion の `docs/launcher-design.md` 7.4。時計にはランチャーを入れ、アプリ（コンパニオン・ChaosWatch）を入れ替える。ControlDeck は目録を配る。
- 置き場の一般化（`firmware.py`）: kind は `companion`（既定。kind 省略はこれ。ファイル名は従来の `m5-stopwatch.*` のまま＝0.4.x の時計・登録済みの版が無変更で動く）・`chaoswatch`・`launcher`（記録のみ。時計へは配らない）。知らない kind は 422。`PUT /companion/firmware?version=&kind=` に kind を足した（古い呼び出しは変わらない）。
- 機器の口（機器の鍵・無ければ 401）: `GET /companion/device/apps` → `{apps:[{id, name, version, size, sha256, min_launcher, url, notes}]}`（url は /api/v1/... の形・bin は Content-Length つき）。診断は kind・slots・ledger も残す（登録済みで配るものだけ）、`GET /companion/device/apps/{id}/bin`（`X-Sha256`・`X-Firmware-Version`・監査 `companion.firmware.download`）。従来の `/device/firmware`・`/device/firmware/bin`・`/device/status` の `firmware` は companion 用にそのまま残す。
- 取り込み（管理者・Cookie）: `GET /companion/apps`（画面の一覧）、`POST /companion/apps/{id}/import`。押したときだけ、`apps.APPS` の表の repo（ControlDeckWatchCompanion・ChaosWatch）の `releases/latest` を GitHub API から取り、`firmware.bin`（と任意の `manifest.json`）を取る。照合: Release の資産の `digest`（sha256）と manifest の `sha256`（あるもの全部）が取った本体の sha256 と一致したときだけ `firmware.publish`。照合の元が 1 つも無い・食い違い・manifest の id 違い・draft/prerelease・資産の URL が repo の Release の外 → 422 で登録しない。表に無い id（launcher を含む）→ 422。取得は `egress.pinned_get_sync`（GitHub のホストだけ）。監査 `companion.app.import`・`companion.app.import_failed`。
- 画面: 設定 › コンパニオン機器の下の「時計のアプリ」（id・版・大きさ・「最新を取り込む」）。
- 試験: `backend/tests/test_companion.py`（模擬の GitHub。目録・bin・sha256・古い口の互換・表の外 422・照合失敗は登録しない・鍵なし 401）。
- 自動の取り込み（2026-12-07 利用者の指定「目録の問い合わせがあれば更新する」）: 機器の `GET /device/apps` のたびに `apps.refresh_on_query`。その機種へ配るアプリのうち、前に見てから 10 分（`REFRESH_SECONDS`）過ぎたものだけ `releases/latest` の tag を見て、登録した版と違えば上と同じ `import_latest`（照合も同じ）。同時に 1 本だけ裏で動かし、機器は 3 秒（`WAIT_SECONDS`）まで待つ（済めばその問い合わせで新しい版が出る。間に合わなければ次の問い合わせで）。失敗しても目録はそのまま返す。監査 `companion.app.auto_import`・`companion.app.auto_import_failed`（username は (device)）。
- 未検証: 実際の GitHub Release の取り込み（ChaosWatch の CI が Release を出すのは別 PR）・実機。
- 取る資産（追記）: ランチャー用の `<id>-launcher.bin` と `manifest.json`（`{id,version,size,sha256}`）。manifest があれば id が一致必須で、bin の名前は manifest の `file`/`bin`（あれば）→ `<id>-launcher.bin`。単体用の `firmware.bin` は manifest が無い古い Release のときだけ。
- 機種ごとの目録（2026-12-06 追加。利用者「M5CoreS3 用の ChaosWatch を ControlDeck に登録しておいて。繋げた機器に対応するアプリだけ選択できるようにして」）:
  - 機種は `firmware.BOARDS`（`stopwatch`＝既定・`cores3`）。置き場は StopWatch が従来の名前のまま（`chaoswatch.bin` など＝本番に登録済みの版・0.4.x の OTA が無変更）、ほかの機種は `<stem>-<board>.bin|json`（例 `chaoswatch-cores3.bin`）。`PUT /companion/firmware?version=&kind=&board=` に board を足した（省略は stopwatch）。
  - `apps.APPS` の各アプリに `boards`（機種 → Release の資産の既定の名前）。コンパニオンは `stopwatch` だけ、ChaosWatch・SplashBox は `stopwatch: <id>-launcher.bin`・`cores3: <id>-cores3-launcher.bin`。表に無い名前の資産は取らない（SplashBox v0.2.0 の `splashbox-cores3.bin` は単体用＝ランチャーへ戻れないので取らない）。
  - manifest は 2 つの形を読む。古い形 `{id,version,size,sha256[,file]}` は上の段が StopWatch 用。新しい形は上に加えて `boards: {"cores3": {"file","sha256","size"}, ...}`（その機種では上の段より優先）。古い ControlDeck は上の段だけを読むので、新しい Release も StopWatch 用は取り込める。
  - 取り込みは機種ごとに照合し、全部が合ったときだけ全部を登録する（1 機種でも食い違い・古い版・manifest が名指しした資産が無い → 422 で何も書かない）。既定の名前の資産が無い機種は飛ばす。応答は `{latest（StopWatch 用。無ければ最初の機種）, boards: {機種: 版}}`。
  - 機器の口: `GET /companion/device/apps?board=stopwatch|cores3` はその機種の bin があるアプリだけを返す。各項目に `board` を入れ、新しいランチャーは自分の機種と違う項目（board なしは StopWatch 扱い）を捨てる（board を知らない古い ControlDeck が StopWatch 用を返しても CoreS3 は入れない）。board を送らない古いランチャーは stopwatch。知らない機種は空の目録。CoreS3 の url は `/api/v1/companion/device/apps/{id}/bin?board=cores3`、StopWatch の url は従来のまま。`GET /device/apps/{id}/bin?board=` は機種の bin を配り、無ければ 404。監査 `companion.firmware.download` に board。
  - ランチャー（souten-yd/M5BootLoader）は自分の機種（`board::kId`）を目録の要求と bin の取得に `?board=` で付ける。
  - 画面の「時計のアプリ」は機種ごとの版（`StopWatch 版 x / CoreS3 未登録`）を出す。試験は `test_apps_per_board_*`・`test_apps_old_manifest_and_old_registration_still_work`。

## 13. USB でつないで登録（2026-12-06 追加）

機器ごとに設定ページ（キャプティブ）で Wi-Fi と番号を入れる代わりに、ControlDeck の PC に USB でつないで画面の「登録する」を押す。
家の Wi-Fi は ControlDeck に 1 回だけ預ける（暗号化）。書き込みは `companion/usb.py` → ランチャーの `prov` / `prov test`
（約束は M5BootLoader の docs/rules.md）。番号の方式はそのまま残す（USB の無い所・ランチャーの無いファーム）。

## 14. アプリの素材の配信と ChaosHead（2026-12-07 追加）
- 目録に `chaoshead`（repo `souten-yd/ChaosHead`・stopwatch は `chaoshead-stopwatch-launcher.bin`・cores3 は `chaoshead-cores3-launcher.bin`。置き場は `chaoshead[-cores3].bin`）。
- 素材の口（機器の鍵）: `GET`／`HEAD /companion/device/apps/{app_id}/data/{path}`。置き場は `data/companion/apps/<id>/data/`（実装は `companion/appdata.py`）。app_id は目録の device のアプリだけ（無ければ 404）。パスは `..`・`.`・空の段・絶対・`\`・NUL を 400、resolve して置き場の外（symlink 含む）も 400、無い・ディレクトリは 404。
- 素材の目録（機器の鍵）: `GET`／`HEAD /companion/device/apps/{app_id}/data-index`。ランチャーが SD の素材を Wi-Fi で差分更新するための一覧（text/plain・UTF-8・改行 `\n`・Content-Length つき・`Content-Encoding: identity`）。1 行目 `CDIDX1 count=<件数> bytes=<合計> rev=<16 桁 hex> root=<SD の置き場> last=<後から置くファイルのカンマ区切り（空なら last=）>`、2 行目以降 `<size> <crc32 8 桁 hex 小文字> <置き場からの相対パス>`（パスのバイト順の昇順）。rev は 2 行目以降の sha256 の先頭 16 桁で、ETag（`"<rev>"`）にも付き、`If-None-Match` が合えば 304。root は `apps.APPS` の `sd_root`（既定 `/apps/<id>/data`、chaoshead は `/`）。last は `sd_last`（この順に最後に置く。置き場に実在する物だけ。chaoshead は voice/index.bin・voice/catalog.json・manifest.json・manifest.bin）。空白・制御文字・`..`・先頭 `/`・`\` を含むパス・symlink は載せない（ログへ警告）。素材が無いアプリは 404。目録は `data/companion/apps/<id>/data-index.txt`（置き場の外）に置き、`import_zip` が入れ替えのたびに作り直す。無い・置き場（data/）の更新時刻より古い・root が表と違うときは、初回の要求で作ってから返す（別スレッド・同時に 1 本）。取得の回数制限は素材の口と同じ枠（機器 1 台あたり毎分 600・超えると 429 と `Retry-After`）。
- Range: `bytes=a-b`・`a-`・`-n` → 206 と `Content-Range`、範囲外・逆転は 416（`Content-Range: bytes */size`）、複数範囲・不正な形は全体（200）。常に `Content-Length`・`Accept-Ranges: bytes`（chunked にしない）。HEAD は同じ見出しで本文なし。
- 守り: 機器 1 台あたり毎分 600 回まで（超えると 429）。監査 `companion.app.data` は同じ機器・同じアプリで 10 分に 1 回だけ（`/bin` は毎回だが、素材は 1 回の取り寄せで数十ファイルになるため間引く）。
- 入れ方（管理者・settings.manage）: `PUT /companion/apps/{id}/data`（本文は zip）。一時の場所へ展開してから丸ごと入れ替える。zip slip・symlink・壊れた zip・空・過大（包み 768MiB・展開後 1GiB・8192 件。2026-12-08 に ChaosHead の声のため 256MiB・512MiB・4096 件から上げた）は拒否して何も変えない。監査 `companion.app.data.import`。
- 試験: `test_app_data_*`・`test_chaoshead_is_in_catalog_per_board`。未検証: 実機・実際の ChaosHead の素材。

## 15. 登録簿: GitHub の URL でアプリを登録する（2026-12-10 追加）
12 章の `apps.APPS`（コードの直書きの表）は、`data/companion/registry.json`（登録簿）に置き換わった。新しいアプリを足すのに ControlDeck の PR・Release は要らない。M5BootLoader の `docs/app-guide.md`（アプリの作り方）は、この章の手順を参照する。

**アプリ側（Release に置くもの）**: 12 章の `<id>-launcher.bin`（機種ごとは `<id>-cores3-launcher.bin`）と `manifest.json`。manifest の項目:
- `id`（必須。`[a-z0-9_-]{1,12}`・`launcher` 不可・既存と重複不可）、`name`（目録とホームに出す名前。無ければ repo 名）、`version`、`boards: {"stopwatch": {"file": "…bin", "sha256", "size"}, "cores3": {…}}`（機種は stopwatch・cores3 だけ。上の段の `file` は StopWatch 用）。
- 素材があるときは `data`（`file`・`size`・`sha256`・`root`・`files`・`bytes`・`catalogCrc`。14 章）。素材の SD の置き場は任意で `sd_root`（既定 `/apps/<id>/data`・`/` か `/a/b` の形）と、最後に置くファイルの `sd_last`（相対パスの配列・最大 16 件）を `data` の中か manifest の最上位に書く。
- 登録の時に最新の Release の manifest を読んで決まる値は、登録簿に写る（以後の変更は反映されない。変えるときは解除して登録し直す）。

**管理者の手順**（設定 › コンパニオン機器 › 時計のアプリ。管理者だけ）: GitHub の URL（`https://github.com/souten-yd/<repo>` か `souten-yd/<repo>`）を貼って「確かめる」（id・名前・機種・素材を見せる。登録簿は変えない）→「登録して取り込む」（最初の取り込みまで行う。取り込みに失敗しても登録は残り、理由が出る）。**登録できるのは持ち主 `souten-yd` の repo だけ**（`registry.OWNERS` の 1 か所・他の持ち主・余計なパス・クエリ・`..` は取りに行く前に 422）。以後は 12 章の自動の取り込み（機器の目録の問い合わせ・10 分に 1 回まで）が登録済み全部に効き、「今すぐ確かめる」で全部を今すぐ見る。「解除」は目録から外す（置き場の bin・素材は既定で残る。エキスパートの「置き場も消す」で消す）。

**API**（管理者）: `POST /companion/apps/inspect {url}`・`POST /companion/apps/register {url}`（201・`{app, imported, import_error}`）・`DELETE /companion/apps/{id}?purge=`・`POST /companion/apps/check`・既存の `GET /companion/apps`（builtin・checked_at・latest_release・error・sd_root・sd_last を足した）。監査 `companion.app.register`・`companion.app.unregister`（取り込みは今までの `import`・`auto_import`）。

**移行**: 登録簿が無い初回の読み込みで、旧表の 5 つ（companion・chaoswatch・splashbox・chaoshead・karaage）を同じ値で書き写す（companion の置き場名 `m5-stopwatch`・chaoshead の `sd_root: "/"` と `sd_last` の 4 つを含む。`builtin: true`）。`firmware.STEMS` は登録簿から決まる（`stem` を持つのは companion だけ）。launcher は登録簿に入れない特別扱い。壊れた登録簿は初期値で動き、ファイルを上書きしない。試験は `backend/tests/test_companion_registry.py`。

