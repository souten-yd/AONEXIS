# サーバーモード（推論 PC。RAM を極限まで空ける）

2026-12-03 利用者「推論 PC の場合、サーバーモードに変更する機能をつけて。RAM 消費を極限まで減らしたい」。
画面表示の入・切（`docs/design-display-power.md`）の続き。画面表示は gdm の stop/start だけ（再起動で戻る）。サーバーモードは
再起動後も入のまま・常駐・モデルの自動解放・メモリ設定まで含める。

## 入で止まるもの・残るもの
| 層 | 入 | 切 |
|---|---|---|
| デスクトップ | `set-default multi-user.target` と gdm の stop（gnome-shell・利用者のデスクトップのアプリ〔Chrome・端末〕が閉じる） | `set-default graphical.target` と gdm の start |
| system の常駐（helper の表） | snapd・ModemManager・bluetooth・cups・colord・switcheroo-control・fwupd・kerneloops を `disable --now`。入の前に有効だったものだけ root 専用の状態ファイル（/var/lib/control-deck/server-mode.json）へ記録 | 記録したものだけ `enable --now` |
| 利用者の systemd のデスクトップ常駐（backend の表） | tracker・evolution・ibus・snapd-desktop・gvfs を stop（デスクトップが止まった後） | ログインし直せば戻る（何もしない） |
| AONEXIS 側 | 使っていないモデルを 10 分で降ろす（`idle_unload_enabled`／短い値は延ばさない）。呼ばれたらロードする動きは変えない。AONEXIS と Noesis の systemd に drop-in `80-server-mode.conf`（`MALLOC_ARENA_MAX=2`・`MALLOC_TRIM_THRESHOLD_=262144`・`MALLOC_MMAP_THRESHOLD_=262144`。Noesis #169 と同じ値。次の再起動から効く） | 設定を戻す（入の後に利用者が変えた値は戻さない）・drop-in を消す |
| 止めない | SSH・Tailscale・NetworkManager・AONEXIS の Web・ゲートウェイ・Noesis・Add-on（MediaForge・SonicForge は各約 95MB。呼ばれたら起きる形が今は無く、止めると MCP の呼び出しが落ちるため。足すなら別の変更） | |

方式: `isolate` は使わない（手で起こした unit・利用者の systemd まで巻き込む）。`set-default` を使うのは再起動後も入にするため（要件）。
復旧は常に画面の「切」か、画面に入れないとき `sudo systemctl set-default graphical.target && sudo systemctl start gdm`。

## 特権 helper
`control-deck-hw-helper server-mode on|off|status` だけ（sudoers に完全一致の 3 行。任意のコマンド・引数は受けない）。止める unit は helper の
`SERVER_MODE_UNITS` の表で固定し、backend の `SYSTEM_UNITS` と一致することを試験が見る。

### 入れ直しの手順（この PR をマージして本番が更新されたあと・利用者が行う）
本番の置き場の端末（tmux・SSH でよい）で `sudo ./deck.sh service` を 1 回（helper・sudoers が入り、AONEXIS が再起動する）。
それまで画面のスイッチは「一度だけの設定が要ります」で押せない。

## 見える化・診断
- 画面: 設定 → 機能と拡張 →「サーバーモード」。確かめの小窓に注意（端末・Chrome が閉じる・tmux/SSH から）。前後の空き RAM（MemAvailable）を保存して表示、プロセスの上位・止める常駐の一覧はエキスパート。
- Home の RAM の札に「サーバーモード」の印（`/home/summary` の `host.server_mode`）。
- 診断「試験の残りのプロセス」（selftest）: 作業場（AONEXIS の置き場の隣の `wt-*`）の中で、起動から 1 時間より古い `noesis.cli run`・`pytest` を数と RAM で出す。片付けは画面の「片付ける」（確かめの小窓・本番の Noesis-linux は作業場の外なので対象外・送る直前に起動時刻を読み直して pid の使い回しを避ける）。
- 再起動後: 状態は `data/server-mode.json`。起動時に `reconcile()` が AONEXIS 側を入に揃える。
