# 導入・設定・日々の操作 / Setup, configuration and everyday commands

README から移した細かい手順です。設定で書ける項目の全部は [config/config.example.yaml](../config/config.example.yaml) にあります。
Each table carries both languages; the full list of settings is in the example config.

## 要る物 / Requirements

| | |
|---|---|
| Linux | Ubuntu 24.04 以降、Python 3.11 以上、Node.js 18 以上。Python と Node.js は無ければ `deck.sh` が apt で入れようとします。systemd のユーザーセッションを使います。<br>Ubuntu 24.04+, Python 3.11+, Node.js 18+. `deck.sh` tries to install missing Python and Node.js with apt. Needs a systemd user session. |
| Mac | Apple シリコン。管理者権限と Homebrew は不要です。端末を切断後も残すには tmux が要ります（`brew install tmux`）。`git` には Command Line Tools（`xcode-select --install`）が要ります。AONEXIS.app は macOS 14 以降用に作られます。<br>Apple silicon. No admin rights or Homebrew. Terminals that outlive a restart need tmux (`brew install tmux`), `git` needs the Command Line Tools. AONEXIS.app is built for macOS 14+. |

## Linux: `deck.sh`

`./deck.sh` は、足りない物を入れ、画面をビルドし、最初の管理者を作り、`http://127.0.0.1:8765` で起動します。コードを新しくした後にもう一度流すと、常駐中のサービスを読み直します。
`./deck.sh` installs what is missing, builds the frontend, creates the first administrator and starts the server. Run it again after pulling new code and it reloads the running service.

| コマンド / Command | すること / What it does |
|---|---|
| `./deck.sh service` | systemd のユーザーサービスに登録し、起動時に動かす / register as a systemd user service, start on boot |
| `./deck.sh status` | 動いているかを見る / is it running? |
| `./deck.sh stop` | 止める / stop it |
| `./deck.sh guard [off\|on]` | ゲームをする PC の番人の様子を見る・しばらく使わせない・元に戻す（[入れ方](setup-gaming-pc.md)） / the gaming-PC guard: show, pause, resume |
| `./deck.sh admin <name>` | 管理者を足す / add an administrator |
| `./deck.sh passwd <name>` | パスワードを変える / change a password |
| `./deck.sh reset-totp <name>` | 2 要素認証で入れなくなったときに外す / recover from a 2FA lockout |
| `./deck.sh backup [dir]` | DB・設定・暗号鍵・ユニットをまとめる（暗号化なし。ログは入らない）。鍵が入るので人に渡さない / back up DB, config, encryption key and units (not encrypted, no logs). It contains the key, so keep it private |
| `./deck.sh restore <file>` | バックアップから戻す / restore from a backup |
| `./deck.sh database <status\|postgresql\|sqlite>` | 使う DB を見る・切り替える / inspect or switch the database |
| `./deck.sh enable-desktop` | この PC の画面をブラウザから使えるようにする（xrdp と guacd）。`--active` で今の画面を共有 / headless remote desktop through xrdp and guacd; `--active` shares the current session |
| `./deck.sh searxng` | Deep Research 用の SearXNG を入れる / install SearXNG for Deep Research |
| `./deck.sh rustxng` | SearXNG の代わりに選べる RustXNG を入れる（使うには設定で検索の窓口に選ぶ。`docs/research-rustxng.md`） / install RustXNG, an optional alternative to SearXNG; select it in Settings |
| `./deck.sh sandbox` | AI の担い手に渡す作業用の箱。認証情報は渡さない / a box for agents to work in, with no credentials passed in |
| `./deck.sh test` | backend の試験を流す / run the backend test suite |
| `./deck.sh dev-check` | 変更が通るべき検査をまとめて流す / the checks a change has to pass |

## Mac: `deploy/macos/install.sh`

```bash
deploy/macos/install.sh [--root <path>] [--port <number>] [--name <name>] [--no-service]
deploy/macos/install.sh --uninstall
```

- 既定の置き場は `~/ControlDeck`、番号は 8765。ログイン時に launchd が起動します。
  Everything goes in `~/ControlDeck`, port 8765, started at login by launchd.
- 最初の管理者は、最後に表示される `create-admin` の命令で作ります。
  Create the first administrator with the `create-admin` command it prints at the end.
- Files と Models で開ける場所は、既定では空です。`config/config.yaml` の `files.allowed_roots` を開けて起動し直します。
  Files and Models start with no folders allowed. Set `files.allowed_roots` and restart.
- Xcode か Command Line Tools があれば `~/ControlDeck/AONEXIS.app` も作ります。専用の窓とメニューバーの項目を持つアプリで、終了してもサーバーは止まりません。
  With Xcode or the Command Line Tools it also builds `AONEXIS.app`, a window plus a menu bar item. Quitting it does not stop the server.
- `--uninstall` は自動起動だけを外し、データと設定を残します。
  `--uninstall` removes the launchd entries and keeps your data.
- 新しいソースで `install.sh` をもう一度流しても更新できます。
  Running `install.sh` again from newer source also updates it.

Linux との違いを線ごとに調べた表は [ROUTE-MAP-MACOS.md](ROUTE-MAP-MACOS.md) にあります。 / The per-route differences from Linux are listed there.

## 更新 / Updating

`git clone` で入れた場合は、画面の「設定 › 更新とバックアップ」から更新できます。手動でも、使っていない時間の自動更新でも動きます。対象は公式リポジトリの正式な Release だけで、タグのコミットを照合してから早送りだけで進めます。先にバックアップを取り、新しい版が起動しなければ前の版へ戻します。DB の形が変わる Release では、自動で戻せないことがあります。Release に署名はありません。

If you installed from a `git clone`, update from *設定 › 更新とバックアップ*, by hand or automatically when idle. It follows published releases of the
official repository only, checks the tag's commit, fast-forwards, backs up first, and returns to the previous version if the new one does not come up.
A release that migrates the database cannot always be rolled back automatically. Releases are not signed.

## バックアップから戻す / Restoring from a backup

バックアップは 2 つあります。

| | 作り方 | 中身 | 暗号化 |
|---|---|---|---|
| 手で持ち出す書庫 | `./deck.sh backup`、または「設定 › システム › バックアップ」 | DB・設定・暗号鍵・管理アプリの定義 | なし（鍵が入る。人に渡さない） |
| 外付けへの毎日の写し | 「設定 › システム › 外付けディスクへの毎日のバックアップ」で合言葉を決めると始まる | 全部の DB・添付・知識・Project Lab・設定・暗号鍵（モデル・ログ・キャッシュは除く） | あり（合言葉が無いと開けない） |

外付けへの写しは、合言葉を決めるまで作りません。合言葉は決めた時に 1 回だけ画面に出ます。この機械には残さないので、紙かパスワード管理のアプリに控えてください。**忘れると、写しは開けません。** 毎日 7 日分と毎週 4 週分を残し、月に 1 回、戻せるかを自動で確かめます（今のデータには触りません）。作れなかったとき・確かめに落ちたときは通知します。

戻すのは、Mac も Linux も同じ順です。**動いているデータを上書きしません**。空のフォルダへ広げてから、人が入れ替えます。

1. 本体を止める（Mac: メニューの「終了」か `launchctl bootout`。Linux: `./deck.sh stop`）。
2. 空のフォルダへ広げる。合言葉を聞かれます。DB ごとに検査（quick_check）の結果が出ます。
   `cd backend && ../.venv/bin/python -m app.database.backup restore <外付け>/AONEXIS/backups/<名前> --to <空のフォルダ>`（写しの一覧は `list`、古い写しは `--copy <名前>`）
3. 今の data フォルダを、別の名前に変えて退ける（消さない）。
4. 広げた `data` を data の場所へ、`projects` を Project Lab の場所へ置く。
5. 本体を起動する。ログインでき、中身が合っていれば、退けたフォルダを消してよい。
6. 「外付けディスクへの毎日のバックアップ」で、合言葉を決め直す（戻した後は切になっています）。

戻るのは、写しを作った時点までです。この機械だけの物のうち、モデル・ランタイム・導入した機能の本体・ログは入っていないので、入れ直します。手で持ち出す書庫は `./deck.sh restore <ファイル>`（本体を止め、今の物を `data/pre-restore-*` へ退け、書庫の DB を検査してから置きます）。

There are two backups: a plain archive you make by hand (`./deck.sh backup`, restored with `./deck.sh restore`), and an encrypted daily copy on the external drive that starts only after you set a passphrase in Settings. The passphrase is shown once and is not kept on the machine; without it the copies cannot be opened. To restore the encrypted copy: stop AONEXIS, run `python -m app.database.backup restore <store> --to <empty folder>`, move the current data folder aside, put the restored `data` (and `projects`) in place, start AONEXIS, then set a passphrase again.

## スマホからつなぐ / Reaching it from your phone

1. `config/config.yaml` の `server.host` を変える（既定の `127.0.0.1` はその機械の中だけ）。 / Change `server.host`; the default only listens on the machine itself.
2. Tailscale か WireGuard の中からつなぐ。インターネットへ直接は出さない。 / Connect over Tailscale or WireGuard. Do not expose it to the open internet.
3. パスキー・端末への通知は HTTPS が要ります。iPhone と iPad の通知は、さらに iOS 16.4 以降と、ホーム画面への追加が要ります。 / Passkeys and push notifications need HTTPS. On iPhone and iPad, push also needs iOS 16.4+ and the app added to the Home Screen.

## 設定 / Configuration

場所は `config/config.yaml`（Mac は `~/ControlDeck/config/config.yaml`）。

| キー / Key | 意味 / What it does |
|---|---|
| `server.host`, `server.port` | 待ち受ける場所。既定は `127.0.0.1:8765` / where to listen |
| `files.allowed_roots` | ファイル操作が触れてよい場所 / the paths file operations may touch |
| `data_dir` | DB・ログなどの置き場 / where the database and logs live |
| `codedev_dir` | OpenCode と Project Lab の作業フォルダ。既定は `data_dir` の隣の `CodeDEV` / project folder for OpenCode and Project Lab |
| `git_apps_dir` | GitHub 画面で管理するリポジトリの置き場 / where GitHub-managed repositories are cloned |

### SQLite の代わりに PostgreSQL / PostgreSQL instead of SQLite

`./deck.sh database postgresql` を使います。先に接続を確かめ、今の SQLite の DB をバックアップします。接続情報は `config/database.env`（0600）だけに置き、ユニット・YAML・ログには書きません。

It verifies the connection first, backs up your current SQLite database, and stores credentials only in `config/database.env` (mode 0600).

### Web ページの読み取りとファイルの保存 / Reading web pages and saving files

- アシスタント・調査・Workflow は、サイトが `robots.txt` で機械での読み取りを断っているページを、既定では読まず、保存もしません。「設定 › AI › 機能ごとの AI › 調査」の「機械での読み取りを断っているサイトも読む」で変えられます（管理者だけ）。対象は、ページの本文を読むこと（ブラウザで開くページ・ニュースの記事のページを含む）と、ファイルの保存です。画像の表示、ページの中のスクリプトが自分で読む通信と先読み、公式の API、RSS、Workflow の HTTP リクエストは対象外です。入にしても、ログイン・403・ロボット確認は回避しません。サイトの規約を守るのは使う人の責任です。
  By default, pages a site disallows in `robots.txt` are neither read nor saved. An administrator can change this under *設定 › AI › 機能ごとの AI › 調査*. This covers reading page text (including pages opened in the browser and news articles) and saving files, but not showing images, requests made by a page's own scripts or prefetching, official APIs, RSS, or the workflow HTTP request node. Logins, 403s and CAPTCHAs are never bypassed, and following each site's terms is up to you.
- ファイル画面のメニュー「URL から保存」で、公開の URL の PDF・文書・画像・音声・動画・zip など（500MB まで）を、開いているフォルダへ保存します。画面を閉じても続きます。同時に受け取るのは 2 件までで、残りは順番を待ちます。相手が遅すぎるとき（60 秒に 64KB 未満）は止まります。再起動で途切れた保存は、続きから始まるか、「中断しました」と 1 日のあいだ出ます。実行ファイルとログイン画面は保存しません。会話では「この PDF を保存して」と頼むと、その会話の資料として残ります（20MB まで。PDF は原本のまま、文字の文書は中身だけ）。
  *URL から保存* in Files saves a public PDF, document, image, audio, video or archive (up to 500 MB) into the open folder, and carries on if you leave the page. Two run at a time and the rest wait; a sender slower than 64 KB per minute is cut off. A save interrupted by a restart either resumes or is listed as interrupted for a day. Programs and login pages are refused. In a chat, ask to save a file and it is kept with that conversation (up to 20 MB; PDFs as the original, text documents as text only).

## 追加の機能 / Optional features

既定では入っていません。「設定」の画面か、次の命令で入れます。 / Off until you ask, from Settings or the command line.

```bash
./deck.sh feature install opencode-v2     # OpenCode v2
./deck.sh feature enable opencode-v2
./deck.sh feature status opencode-v2
```

OpenCode を入れると、ゲートウェイの宛先と鍵は自動で設定され、Workflow に `code.agent` のノードが増えます。既定のモデル `auto` は、読み込み済みのモデルを使います。`implement` と `fix` はファイルを書き換えるので、先に commit してください。止めるときは `feature disable`、消すときは `feature uninstall` です。

OpenCode wires itself to the gateway and adds a `code.agent` workflow node. The default model `auto` uses whichever model is already loaded.
`implement` and `fix` rewrite files, so commit first.

別に動かしている Web アプリは、GUI の拡張として登録できます。 / Standalone web apps can be registered as GUI plugins: [Plugin SDK](plugin-sdk.md)

基板のファンと温度を読むには [motherboard-sensors.md](motherboard-sensors.md) を見てください。

## フォルダ / Layout

| | |
|---|---|
| `backend/` | FastAPI のサーバー / FastAPI backend |
| `frontend/` | React・TypeScript・Vite の画面（PWA） / React + TypeScript + Vite frontend |
| `scripts/` | 補助のスクリプト / helper scripts |
| `deploy/` | Linux の systemd ユニットと Mac の導入 / systemd units and the Mac installer |
| `docs/` | 要件・設計・実装の記録 / requirements, design notes, implementation records |
