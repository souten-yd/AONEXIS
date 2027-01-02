# セキュリティモデル

## 脅威モデル

本アプリは PC 全体を操作できるため、侵害されるとホスト全権掌握に等しい。
そのため「初期状態は閉じる・特権は分離する・すべて記録する」を原則とする。

## 原則と実装

| 原則 | 実装 |
|---|---|
| root で動作させない | web は一般ユーザー。setup/install スクリプトは root 起動を拒否 |
| 特権操作の分離 | 再起動/シャットダウンは固定argvの `systemctl reboot/poweroff`（即時選択時だけ固定`--force`）をlogind/polkit境界で実行。任意commandは受け取らず、設定時はTOTP再認証を要求 |
| AMD GPU制御 | Webは一般ユーザー。`deck.sh service`がroot所有の専用helperと限定NOPASSWD規則を登録。helperはAMD BDF・実機cap/DPM levelを再検証し、電力/MCLK/SCLK属性以外を変更しない |
| system service制御 | Webは一般ユーザー。設定の固定ID／unit／start・stop・restartをroot所有catalogへ導入し、root所有・非symlink helperが固定`/usr/bin/systemctl`だけを配列実行。APIから任意unit／action／shellを渡せず、killも禁止 |
| 任意コマンド初期無効 | `security.allow_arbitrary_commands: false`。登録済みアプリ実行のみ。例外は、それ自体が任意のプログラムを動かす機能で、権限で守る: 端末（`terminal.use`）、アプリの登録と試し実行（`apps.edit`）、Workflow のビルドのノード（`workflows.edit`） |
| 許可コマンドHC | ローカル設定の固定ID→固定argvだけを選択可能。APIへargvを返さず、認証語を拒否し、出力破棄・resource上限付きsystemd user transient unitで最大4並列実行 |
| 接続の名前 | 知らないドメイン名の `Host` は、いちばん外で断る。「開ける名前」 |
| shell=True 禁止 | 本体の subprocess はすべて配列引数。`shell=True`・`os.system` などが 1 つも無いことを試験が全部のソースで見る。利用者の端末（`terminal.use`）と、隔離した箱の中の実行は別 |
| パス検証 | すべてのファイルパスは `Path(p).resolve(strict=...)` で正規化し、許可ルート配下（`os.path.commonpath`）を検証。symlink は resolve 後の実体で判定。詳しくは「ファイルアクセス」 |
| アーカイブ | ZIP／tar.gzの作成・展開は許可root内の一時pathへ実行し、Linux `renameat2(RENAME_NOREPLACE)`で原子的公開。`..`／絶対path／重複・競合path、symlink／hardlink／特殊file、10万項目超、設定size上限超、16MiBを超える200倍超の展開率、空き容量不足を拒否し、既存pathを上書きしない。管理backup restoreも既知root・通常file／directory限定の同等境界で展開する |
| 監査ログ | ログイン成功/失敗、アプリ登録/編集/削除/起動/停止/強制終了、ログ削除、電源操作、ユーザー/権限/設定変更を AuditLog へ記録 |
| 秘密情報のマスキング | 環境変数の値のうち TOKEN/SECRET/PASSWORD/PASS/API_KEY/PRIVATE_KEY/AUTH/COOKIE を含むキーは表示・ログ出力時にマスク。DB 保存時は暗号化（Fernet、鍵は data_dir 内 0600） |
| レート制限 | 直接peer IPごとにAPI 5,000回/分、download 300回/分、WebSocket handshake 300回/分（設定可能）。HTTP超過は429 + Retry-After、WebSocketは4429で拒否。未設定の転送headerは信用せず、bucket数も20,000へ制限 |
| ユーザー／Role管理 | `users.manage`必須。Custom roleへ付与・ユーザーへ割当可能な権限は操作者自身の権限subsetだけ。preset role不変、最後の有効administratorと自分自身の管理画面経由降格／無効化／password resetを拒否。role・状態・password・Custom role権限変更時は対象sessionを失効 |
| PostgreSQL credential | URLはYAML／unit本文へ書かず、固定`config/database.env`だけに保存。起動前に`O_NOFOLLOW`、通常file、実行user owner、0600、4KiB、固定1行、SQLite／PostgreSQL方言を検査。診断はbackend／host／port／databaseだけを表示し、pg_dump／pg_restoreはpasswordをargvへ渡さない |
| ネットワーク | 既定 127.0.0.1:8765。0.0.0.0 設定時は起動ログと UI に警告。HTTPS は前に置く中継（Tailscale Serve など）で付ける。中継の設定例は同梱していない |

## 認証

- パスワードハッシュ: Argon2id（argon2-cffi デフォルトパラメータ以上）
- セッション: 256bit 乱数トークン。DB には SHA-256 ハッシュのみ保存。
  Cookie 属性: `HttpOnly; SameSite=Lax; Path=/`（HTTPS 時 `Secure`）。
  `security.session_timeout_minutes` は既定 `43200`（30 日）。使わない時間（分）がこれを超えると失効し、`0` にすると期限なし。
  期限なしの場合も Cookie の保存期間は365日とし、認証済みHTTPアクセスで更新する。
  Cookie削除・ブラウザの保持制限・365日以上の未アクセスでは再ログインが必要。
  期限なしにしたときは、有効なセッションも次の認証時に期限なしへ移る。既に失効・取消されたセッションは復活しない。
  ログアウト・パスワード変更・セッション取消・ユーザー無効化は引き続き認証を拒否する。
- TOTP（Phase 7）: RFC 6238、シークレットは暗号化保存。リカバリーコード対応。
  6 桁の番号は 1 回だけ使える（ログイン・登録の確認・無効化・パスキーの登録・電源の操作のどれでも）。通した時間の段を `data/totp-used.json` に持ち、
  起動し直しても、同じ段とそれより前の段は通さない。時計の前後 1 段のずれの許しは変えていない。続けて使うときは、次の番号（長くて 30 秒後）を入れる。
  覚えのファイルが壊れていれば作り直し、書けなければ警告を残して通す（締め出さない）。その間、2 度目を断るのは同じプロセスの中だけになる。
- `security.totp_requirement`は`optional`／`administrators`／`all`。必須対象が未設定の場合は、認証済みsessionを
  enrollment専用の`me`／`setup`／`verify`／`logout`だけへ制限し、その他RESTを403、WebSocketを4403で拒否する。
  設定完了後に通常権限へ戻し、必須対象によるTOTP無効化は監査付きで拒否する。legacyの
  `require_totp_for_admin: true`は`administrators`と同じ強制として扱う。
- ログイン試行はレート制限し、失敗を監査ログへ記録する。
- パスワードログイン成功時にブラウザへユーザー名だけを記憶し、次回はそのユーザーの
  パスワード入力から開始する。別ユーザーへの切替は可能。パスワード・認証コードは保存しない。
- 顔認証等はWebAuthnパスキーで扱い、顔画像をサーバーへ送信・保存しない。端末によって
  Face ID／指紋／PIN等を使う。HTTPS（localhostはHTTP可）が必要で、登録したRPの接続先で使う。
  登録には既存sessionと現在のpassword、有効な場合はTOTP／recovery codeによる再認証が必要。
  認証器のuser verificationを登録・ログインとも必須とし、公開鍵・署名・RP ID・Origin・
  challenge・user handle・sign counterを検証する。パスキーログインに追加TOTP入力は不要だが、
  組織のTOTP enrollment必須ポリシーは引き続き適用する。
  challengeは5分の単回使用で、HttpOnly／SameSite=Strict cookieへ結び付け、登録では
  既存sessionとuserにも束縛する。失敗時も消費し、DBの条件付きDELETEで再利用を防ぐ。
  公開鍵の一覧露出はせず、管理APIは本人に限定。登録・削除・ログインを監査する。
- パスワード変更は現在のパスワードで再認証し、成功時に本人の全セッションを失効する。失敗は接続元+user単位5回/15分、
  TOTP有効化確認／無効化は各5回/5分に制限し、成功／失敗／制限を秘密値なしで監査する。
- ログイン／TOTP／パスワード変更の失敗counterも最大20,000 keyへ制限し、異なるusernameの大量送信でmemoryを無制限に消費しない。
- 全APIには接続元別の共通上限を置き、ダウンロードとWebSocket接続は別の低い上限を使う。
  `/health`と`/meta`は死活監視を妨げないよう除外する。リバースプロキシ利用時も、信頼済みproxyの明示設定を実装するまでは
  `X-Forwarded-For`等をrate-limit keyへ使わず、ASGI serverが確定した直接peerを使う。
- ユーザー作成／表示名・role・有効状態・password変更とCustom role作成／権限変更／削除は監査する。
  password hashや入力値、permission本文は監査metadataへ含めず、変更field名、件数、session失効有無だけを記録する。

## CSRF

Cookie セッションのため、状態変更メソッド（POST/PATCH/PUT/DELETE）は
`X-Requested-With: ControlDeck` ヘッダーを必須とする（フォーム送信・単純リクエストでは付与不可能）。
加えて SameSite=Lax でクロスサイト POST の Cookie 送信を遮断する。

ヘッダーを求めないのは、Cookie を読まず別の鍵で守る入口だけ: `/hooks/`（道に入る鍵）、`/llm/`（API キー）、
`/addon-runtime/`（Add-on の短い鍵）、`/companion/device/`（機器の鍵）、`/addons/agent-mcp/`（Bearer があり Cookie が無いときだけ）。
管理者の Cookie が付いていても、鍵が無ければこれらの入口は断る。

ほかの機械の画面からこの機械の API を使わせる口（`/llm/v1/lend/desk`。`docs/one-desk.md`）は、鍵と許可を確かめた後、同じプロセスのアプリを ASGI の scope の印 `aonexis.acting`
（`security/deps.py` の `Acting`）で「許可した管理者」として呼ぶ。印は scope にだけあり、見出し・query・Cookie からは作れない。中へ渡す見出しは `addons/desk.py` の `PASSED` だけで、Cookie・鍵は渡さない。
通す道は `addons/desk.py` の `ROUTES` の表だけで、行ごとに要る許可の種類（画面だけ・端末も・箱が前提）を書く。種類の無い行があると起動しない。端末と CLI は画面の許可（`desk`）とは別の許可（`shell`）で、初めは切。端末を許していない相手が使った会話・作業場の AI には、箱の外で動く道具と管理の道具を渡さない（`addons/desk_marks.py`。`one-desk.md`）。

## WebSocket

接続時に (1) セッション Cookie 検証 (2) Origin ヘッダー検証（許可オリジンのみ）
(3) 対象リソースの権限確認 を行い、失敗時は 4401/4403 で即時クローズする。
接続元別上限を認証より前に検査し、超過時は4429で即時クローズする。
開発サーバーの画面・Add-on の枠・機器の中継は Cookie ではなく短い鍵で確かめ、鍵が合わなければ開く前に閉じる。

## 開ける名前（Host の検査）

自分のドメインの向き先を、途中で家の機械の番地へ変える頁（DNS rebinding）は、同じ生まれの頁として専用のヘッダーも `Origin` も付けられる。
そこで、HTTP と WebSocket のいちばん外で、宛先の名前（`Host`）を確かめる（`security/hosts.py`）。

- いつでも開ける: IP の番地、点の無い名前（`localhost`・Tailscale や家の短い名前）、`.local`・`.lan`・`.home`・`.home.arpa`・`.internal`・`.localdomain`・`.localhost`、`.ts.net`。
  どれも、だれかがインターネットで登録して好きな番地へ向けることができない名前なので、広く通しても守りは弱くならない。
- ふつうのドメインは、`server.public_url` の名前と、覚えた名前（`data/known-hosts.json`、20 個まで）だけ。覚えるのは、設定の「開ける名前」で足したときと、
  管理者のログインが続いているブラウザがその名前で開いたとき（Cookie は名前ごとなので、向き先を変えた頁には付いて来ない）。後者は監査に `host.learned` で残る。
- 止まる場面: 自分のドメインで、ログインの切れたブラウザから、更新の後にはじめて開いたとき。画面に理由と直し方が出る。番地か Tailscale の名前で開いて足すか、`server.public_url` に書く。
  **この検査が入る版へ更新する前に**、自分のドメインを `config.yaml` の `server.public_url` に書いておけば止まらない（更新の後に初めて起きるときから効く）。更新の案内と公開文には、`implementation-status.md` の同じ版の「更新の案内」の文を使う。
- 形の正しくない `Host` と、2 つ以上の `Host` は、いつでも断る。`Host` の無い要求（ブラウザは必ず付ける）は通す。
- 見ない口: Cookie を読まずに自分の鍵か番号で守る口（`/hooks/`・`/llm/`・`/addon-runtime/`・`/companion/device/`・`/link/info`・`/link/pair`）と `/health`。
  `/llm/` を鍵なしで使える「手元」の判定は、別に loopback の名前だけを受ける（下の「手元の扱い」）。

API の一覧は `GET /api/v1/openapi.json` で、管理者（`settings.manage`）だけに出す。前の `/openapi.json` は無い。

## 入口の全数の検査

`backend/tests/test_every_entry_is_guarded.py` が、組み上がった本体の HTTP と WebSocket の入口を全部取り出し、本当に要求を送って確かめる。

- 名乗らない相手・違う鍵の相手は断る。ログインの要らない入口は、理由と返す番号を試験の `OPEN` に書いた物だけ
  （死活・画面の名前・ログインそのもの・機器の組み付けなど）。
- 状態を変える入口は、専用のヘッダーか別の鍵が無ければ動かない。どの権限が要るかも宣言する（自分の設定だけを変える入口は `LOGIN_ONLY`）。
- WebSocket は、別のサイトから Cookie 付きでつながせない。ログイン中の利用者には開く（関所を付けた入口が、内部の誤りで開かないのを見つける）。
- 入口が無い 404 と、無い道の WebSocket が閉じることは「断った」と数えない。画面のファイルを返す受け皿は対象から除く。

## ほかの AONEXIS とのつなぎ

6 桁で 2 台をつなぐ口（`docs/connect-machines.md`）のうち、鍵なしで受けるのは `GET /api/v1/link/info` と `POST /api/v1/link/pair` だけ。
逆向きを入れる `POST /api/v1/llm/v1/lend/back` は、番号でつないだ相手の鍵と許可が要り、番号 1 つにつき 1 回だけ受ける。

- 受けるのは、この機械の中・Tailscale の住所・https から来たときだけ（家の LAN の平文では、番号と鍵が見える）。住所は kernel が教える物を見て、中継の見出しがあれば https のときだけ受ける。
- 番号は管理者が出した時だけあり、10 分・1 回きり・間違い 5 回まで。相手の住所ごとに 1 分 10 回まで。
- 渡す鍵は、つないだ相手ごとに別。ハッシュだけを持ち、「ほかの機械へ貸す」で取り消すと、その相手の鍵と許可だけが使えなくなる。
- つないだ機械の住所は、その機械の登録だけが持つ。通信はその住所と番号のほかへは出ず、`egress.lan_allowed_hosts`（ワークフロー・Web の読み取り・通知などの方針）は広がらない。名前は引き直さず、転送も辿らない。
- 相手が知らせてきた宛先を見に行くのは、Tailscale の住所だけ・3 つまで。いまつないだ機械だと確かめられなければ、鍵を送らない。

## 手元（同じ機械）の扱い

LLM ゲートウェイなど一部の入口は、同じ機械からの要求を鍵なしで受ける。「手元」とみなすのは、次の全部がそろうときだけ（`security/localhost.py`）。

- つないできた相手が loopback で、専用のヘッダー（`X-Requested-With: ControlDeck`）を付けている
- 中継が付けるヘッダー（`Forwarded`・`X-Forwarded*`・`X-Real-*`・`X-Client-IP`・`X-Original-*`・`CF-*`・`Tailscale-*` など）が 1 つも無い。下線で書いた名前（`X_Forwarded_For`）も同じ
- `Host` が 1 つだけで、`localhost` か loopback の IP（と番号）の形そのもの（DNS を付け替えた外のページと、読み方のずれる書き方を除くため）
- HTTP/1.1 以上の要求（同梱の呼び手はどれも 1.1。ヘッダーを足さない中継には、1.0 でつなぐ物が多い）

**中継を前に置く人へ**: nginx の既定の `proxy_pass` は、中継の印になるヘッダーを付けず、`Host` も中継先の名前（`127.0.0.1`）に書き換える。
HTTP/1.1 でつなぐ版や設定では、このままだと外からの要求と手元の要求を見分けられない。必ず次の 2 行を入れる。

```nginx
proxy_set_header Host $host;
proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
```

ほかの中継でも、外から来た要求に `X-Forwarded-For` か `Forwarded` が付くことを確かめる。付けられない中継（TCP をそのまま渡す物など）は前に置かない。
同じ機械からも鍵を必須にする設定は、まだ無い。

## 外への通信

- 登録したアプリの画面を中継するときは、本体のログインの Cookie をアプリへ渡さず、アプリの返事からも、ログインを消す・すり替える
  `Set-Cookie`（名前の無い物も）と `Clear-Site-Data` を落とす。
- 相手を利用者や外の内容が決める取得は `web_collector/egress.py` を通す。名前を引いた結果が公開のアドレスのときだけ、その IP に固定してつなぎ、
  転送のたびに確かめ直す（内部・loopback・link-local・予約・NAT64・IPv6 site-local は断る）。配布元の決まった取得は相手の名前も固定する。
- `./deck.sh route-verify` が、本体の素の通信の呼び出し（httpx・urllib・requests・socket・websockets・smtplib・Hugging Face など）を数え、
  理由を記録していない物があれば不合格にする。
- 秘密の会話と、クラウドへ出さない指定の経路は `docs/PROTECTED-KNOWLEDGE-ROUTES.md` に従う。

## 会話の添付

ナレッジ・特許・Workflow・プロジェクトは、権限のある利用者どうしで共有する。会話の添付の置き場（`chat-<会話 ID>`）だけは会話の持ち主の物で、
名前や文書の参照を受けるナレッジ・検索・特許・会話の入口は、他の人の添付なら 404 を返す（`knowledge/chat_space.py`）。
パス・クエリ・本文（種類の書き方に依らず JSON として読める物とフォーム、入れ子の中も）を見て、抽出とリンクの番号は元の文書に直して確かめる。
参照（分野:番号）を読むのは `documents.parse_ref` の 1 か所で、番号は ASCII の数字 18 桁まで。別の綴りで関所を抜けられないようにするため。
1 つの要求で見る値の数には上限があり（値 10 万・参照 5,000・抽出とリンク 200）、超えたら 413 で断る。
一覧やごみ箱にも出さない。管理者（`settings.manage`）は、持ち主のいなくなった置き場を片付けることだけできる。

## Workflow のコマンドとノード

- `git` のノードは、操作ごとの表（`workflows/git_node.py` の `COMMANDS`）にある引数だけを受ける。表に無い物・省略した綴りは断る。
  引数が指すファイル、この機械の中の相手、`clone` の行き先（省いたときも先に決める）は、Files と同じ決まりで確かめる。
- リポジトリの中の設定とフックから、別のプログラムを起こさせない（`security/git_guard.py`。チームの git・取得したアプリの更新・プロジェクトの一覧・
  範囲の監査も同じ部品を通る）。利用者自身の `~/.gitconfig` は信用し、リポジトリの中（`.git/config` と、そこから取り込むファイル）だけを見る。
  - いつも切る: フック・fsmonitor・編集の道具・頁送り・`ext::` の通信。
  - リポジトリの側の値だけを効かなくして動かす: 差分の表示の道具（`diff.*.command`・`textconv`。切る引数の無い `status -v` と `commit -v` だけ断る）、
    署名の道具（`gpg.*program` は `~/.gitconfig` の値か git の既定を使う）。
  - 決まった値だけ通す: git-lfs、GitHub CLI（決まった置き場の物）、OS と Git Credential Manager の資格情報の保管、`store --file`（Files で書ける場所）、
    `merge=ours` の `true`、`ssh` と安全な引数（`-i`・`-p`・`-F /dev/null`・`-o StrictHostKeyChecking` など。`ProxyCommand` や別の設定ファイルは断る）。
  - 残り（nbstripout・git-crypt などの変換フィルタ、そのほかの命令）があれば、git を動かさずに理由を返す。自分で入れた道具なら
    `git config --global` へ移すと動く。
- 変わっていない設定と索引のために git を起こし直さない。控えの鍵は中身そのもの（更新時刻や大きさは、書き換えた側が元に戻せるため使わない）。
  控える量は結果の大きさで区切る。索引の中身が 2 つのファイルに分かれているときは控えない。
  どのファイルを読むか・取り込み先を開けるかは毎回確かめる。
- 動かさなかったフックがあれば、git ノードの結果（`note`）とアプリの「保存」に名前を出す。Git LFS のリポジトリからの `push` は、中身を送るフックが
  動かず目印だけが届くので断る（`git lfs push` で先に送り、`--no-verify` を付ければ送れる）。
- リポジトリの実体・借りている置き場・`.git` の中のリンク・作業ツリー・設定が指すファイルや相手が、Files で開けない場所にあるときは断る。
  相手の相対パスは git と同じく作業ツリーの一番上から（`clone` だけ今いる場所から）数え、`insteadOf` の書き換えは前と後の両方を確かめる。
  断りの文に、ファイルの中身は入れない。
- git を動かせなかったこと（断り・時間切れ・故障）は、「変更なし」「一覧が空」と区別する。チームの作業フォルダとブランチは、状態を確かに読めて、
  未コミットの変更も、どこにも取り込んでいないコミットも無いと分かったときだけ消す（`commander/team_git.py`）。取り出してあるサブモジュールの中も同じく確かめ、取得元に無いコミットや退避があれば残す。控えが壊れているときも残す。
  残した物と理由、`.gitignore` に当たるため一緒に消えたファイルの数は画面に出す。
- よくある設定 39 種類で、アプリの更新・git ノード・チーム・監査が動くかを `tests/test_git_everyday_settings.py` が見張る。止まる物の一覧は固定。
- 確かめてから git が動くまでの間に、同じ利用者の別のプログラムが `.git` を書き換えることまでは防げない。
- DB のノードは、SQLite のファイルなら接続 URL の書き方に依らず Files と同じ決まりで確かめ、確かめた場所だけを開く。
- ノードが起こすコマンドへ、データベースの接続先（合言葉入り）の環境変数を渡さない。

## 作業の箱

OpenCode・担い手の CLI・スキル・ビルド・Lean・Project Lab は、Linux では rootless の podman、Mac では `sandbox-exec` の中で動かす（`maintenance/sandbox.py`）。

- 箱が使えないときは、どの OS でも動かさずに理由と直し方を出す。囲い無しで動かす代わりの道は無い。
- 上限は共通の 1 か所: 権限を全部外す（`--cap-drop=all`・`no-new-privileges`）、プロセスは 4,096 まで、メモリは作業の種類ごと（既定 4 GB。開発とビルドは `security.box_memory_gb`、
  0 なら機械の 1/3 で最低 8 GB）。超えて止まったときは、上限のためだと画面に出す。Mac にはメモリの上限を掛ける仕組みが無い。
- Project Lab の実行には、`data`・鍵・控えの写し・利用者の bus と `/run` のソケットを見せない。USB とシリアルは、設定で渡した物だけ。ホームへ直に書く控え（`~/.cache` など）は、プロジェクトごとの場所に分かれる。
  Ubuntu 24.04 など、AppArmor が利用者の名前空間を絞る OS では、systemd の利用者ユニットの場所の守り（`InaccessiblePaths` など）が黙って効かない。そこで、ユニットの中で同じ箱を起こす（`project_lab/run_box.py`）。
  つないだ共有フォルダが答えない（相手の機械が寝ている）ときは、そこだけを空の読み取り専用で覆う。親（`/home` など）は見える。

## 部品と依存

- 部品の導入（npm・pip・配布元のスクリプト・モデルのエンジン）には、環境変数を `features/part_env.py` で選んで渡す。PATH・中継・取得元・置き場・GPU の調整は渡し、
  鍵の入る変数と、本体の起動の設定は渡さない。pip と uv の追加の取得元、`LLAMA_ARG_*`・`PYTORCH_*` も渡す（鍵の名前の付く物は除く）。取得元の住所に名前と合言葉を書いていると部品にも見えるので、`PIP_CONFIG_FILE` の先のファイルか、合言葉の要らない住所を使う。
  `HF_TOKEN` はどの部品にも渡さない（モデルは AONEXIS が取り、部品には手元のファイルを渡すので、使う部品が無い）。`HF_TOKEN`・`SSH_AUTH_SOCK` のほか、表に無い変数を頼りにしていた導入は失敗する。足すときは、この 1 か所へ足す。
- まだ無い物（形だけ決めた。道具の取得が要るので、入れるときに利用者の許しをもらう）:
  - **lock**: `backend/requirements.txt` は人が直す元のまま残し、`uv pip compile --generate-hashes --universal --python-version 3.11` で `backend/requirements.lock` を作ってコミットする。
    導入と更新は `pip install --require-hashes -r requirements.lock` だけを使う。元を変えて lock を作り直し忘れたときは、試験で不合格にする。Mac の uv は今の固定版を使う。
  - **脆弱性の検査**: 週に 1 回、司令塔の 1 台だけで、`pip-audit -r requirements.lock --require-hashes --disable-pip` と `npm audit --package-lock-only --json` を、今ある「予定」の仕組みから動かす。
    外へ出るのは部品の名前と版だけ。結果は「更新と管理」に、名前・重さ・直った版を並べ、新しく見つかった重い物だけを通知する。自動では更新しない。
    調べられなかったときは「問題なし」ではなく「調べられていない」と出す。GitHub の CI は増やさない。

## 更新の確かめ方

- 本体の更新: 配布元は公式リポジトリに固定。GitHub の API（TLS）が示す最新の Release のタグと、取得した commit の SHA が同じで、
  今の版から早送りできることを確かめ、更新前のバックアップと、起動しないときの巻き戻しを行う。**発行者の署名は確かめていない**
  （GitHub と TLS を信用している）。
- Add-on の配布物: 目録に発行者の公開鍵がある物は Ed25519 の署名と SHA-256・大きさを確かめる。鍵の無い物は SHA-256 と大きさだけ。

## バックアップ

バックアップには DB・設定・暗号鍵が入る（書庫は暗号化しない）。書庫と既定の置き場は本人だけが読める権限（0600 / 0700）にする。
前の版が作った書庫と置き場も、次のバックアップでそろえる。自分で選んだ置き場は、書庫だけを 0600 にし、フォルダの権限は変えない。
Files の画面からは開けない。持ち出すときは、暗号鍵ごと渡すのと同じ扱いにする。

## Mac

- 自動起動は、ログインした利用者の権限の launchd（LaunchAgent）だけ。管理者権限は使わない。設定ファイルは 0600、umask は 077。
- 箱は `sandbox-exec` の「全部断る」から始め、見せる場所・書ける場所・通信先だけを開ける（`platforms/seatbelt.py`）。
  同じ利用者の別のプロセスの引数と環境変数は macOS では隠せないので、鍵を引数と環境変数に持ち続けない。
- AONEXIS.app は `127.0.0.1` の本体を開くだけで、別のサイトは普段のブラウザで開く。署名はその Mac の中だけで使える形（ad-hoc）で、公証はしていない。
- モデルの共有は、入れたときだけ LAN と tailnet で待ち受ける。鍵は無く、`allowed_peers` の相手だけを受ける。信用できる相手だけを書く。

## systemd ユニット生成の安全性

- ユニットファイルは Python 側でフィールドごとに検証した値のみを埋め込む
  （パスは絶対パス + 存在確認 + 許可検証、引数は systemd-escape 相当のクォート処理）
- `ExecStart` は実行ファイルの絶対パス + 引数リスト。シェル経由起動を生成しない
- 環境変数キーは `[A-Za-z_][A-Za-z0-9_]*` のみ許可。`LD_PRELOAD` / `PYTHONPATH` / `BASH_ENV` /
  `ENV` / `PROMPT_COMMAND` は警告対象
- ユニット名はサーバー側生成の ID のみから構成（ユーザー入力を含めない）

## ファイルアクセス（Phase 4）

- 許可ルートは設定 `files.allowed_roots` で明示したもののみ
- 許可ルートがホームなどデータの置き場を含んでいても、`data/` の中は開けない（会話・鍵・アカウント・ごみ箱など）。
  モデル・書庫・成果物など利用者の物の場所だけは開ける。`backups/`・データベースの接続設定（控えと一時ファイルも）も開けず、本体の設定は書けない
- 本体が実際に使うプログラムは、読めるが書けない: 動かしている Python（仮想環境とその元。OS の Python なら標準の部品だけ）、使っている `gh` とリンク先、
  導入先（`CONTROL_DECK_ROOT`）の `bin`・`venv`・`python`・`tools`・`run`・`config`・`env.sh`。隣にあるだけの利用者のフォルダは断らない
- 開けない場所を中に含むフォルダは、写す・動かす・名前を変える・消す・固めることもできない。まだ無い拒否の場所を、改名・移動・展開・clone で作ることもできない
- 検証手順: 受領パス → `realpath` → 許可ルートいずれかの配下か `commonpath` で判定 → 拒否時 403
- 初期拒否: `/etc`, `/root`, `/proc`, `/sys`, `/dev`, `~/.ssh`、`~/.config/gh` など決まった鍵の置き場は、許可ルートに入っていても断る。起動時に動く設定は書けない
- ZIP 展開時は各エントリの展開先を同様に検証（ZIP Slip 対策）
- アップロードはサイズ上限・チャンク検証

## エラーハンドリング

内部例外はサーバーログへ、クライアントには汎用メッセージ + エラー ID を返す。
スタックトレースを API レスポンスへ含めない。

入力の形が違うとき（422）の答えは、場所・種類・理由だけで、送られた値は返さない。

## 端末と AI チームの持ち主

端末・Nexarch のコンソール・端末の自動実行・AI チームは、作った本人と管理者（`settings.manage`）だけが、見る・つなぐ・変える・消すことができる。
ほかの人には「無い」と答える（一覧に出ない・404・WebSocket は 4404）。決まりは `security/deps.py` の `sight` 1 つで、ホームの要対応・Project Lab のチームの欄・
会話の道具も同じ物を使う。端末の持ち主は tmux の側に付くので、本体を起動し直しても残る。持ち主の記録が無い物（前の版で作った物）は、管理者の物として扱う。

これは画面と API の上の区切りで、OS の区切りではない。**端末を使える人は、この PC のファイルと設定を全部読み書きでき、管理者と同じ力を持つ。**
最初からある役割 operator にはこの権限（`terminal.use`）が入っている。設定 › ユーザーと権限 は、役割を選ぶ所でそのことを言葉にする。
信用しきれない人には、端末を外した役割を作って割り当てる。

## 送られて来る本文の大きさ

受け口の外側（`security/body_limit.py`）で、1 回の本文を 2 MB までにする（`security.max_body_mb`。0 で上限なし）。長さを名乗る物は読む前に、
名乗らない物（chunked）は届いた分を数えて、超えた所で 413 を返す。添付・Files・資料・ワークフローと Webhook・LLM の口・貸し借りと写し・Add-on と登録アプリの画面など、
大きい物を受ける口は同じファイルの表 `WIDE` に書く。口ごとの細かい上限は、今までどおり口の側にある。
ファイルや生の本文を受ける口を足して表へ書き忘れると、`tests/test_body_limit.py` が落ちる。中身が自由な JSON は、作る口（取り込み）と保存の口の上限がそろうことを見る。

広い上限を使うのは、ログインの Cookie か鍵らしい物（`Authorization`・Add-on の枠の鍵・道に入る鍵）が付いた要求と、手元からの LLM の口だけ。どれも無ければ 2 MB で断り、
答えは 401「認証が必要です」。**ここで見るのは付いているかどうかだけで、本物かは口の側が確かめる。** 添付のようにファイルを受ける口は、その確かめより先に本文を受け取るので、
鍵の形だけを付けた要求でも、本文はその口の上限まで届き得る（断った後には残らない）。登録アプリの画面（`/appview/`）の中継は本文を全部ためてから渡すので、257 MB までにしている。

## ログに残さない物

アクセスログ（HTTP と WebSocket）では、URL に入る鍵を `…` に替える（`security/log_keys.py`）。道に鍵が入る口（Webhook・Project Lab の下見と画面・ほかの機械の下見）と、
鍵らしい名前（token・password・pwd・jwt・session・otp・authorization など）の query の値。名前で見分けるので、知らない名前の query に入った鍵は消せない。口を足したときの消し忘れは、本体のルートから数える試験（`tests/test_log_keys.py`）が見つける。
前の版が書いたログの行は、そのまま残る。
