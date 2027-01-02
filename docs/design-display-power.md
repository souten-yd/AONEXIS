# 画面表示の入・切（RAM の解放）と Files のデータディスクの根

2026-11-30 利用者の依頼。① 「RAM の占有を解放するため、ディスプレイ表示の有効化／無効化を選択できるようにして」
② 「Files にて /data1tb、/data2tb をルートとして選択できるようにして」。

## ① 画面表示

### この機械の実測（2026-11-30・読むだけ）
- 表示の作り: gdm（GNOME on Wayland・Xwayland あり）、`systemctl get-default` = graphical.target、gdm は自動ログイン。
  利用者の systemd は linger 有効（ログアウトしても AONEXIS・ランタイムは残る）。
- 表示に使う GPU: gnome-shell の描画は内蔵 GPU（boot_vga=1・VRAM 2 GB のうち約 0.69 GB を使用）。
  R9700（34 GB）への表示の VRAM 使用は 0（gnome-shell の R9700 側の fd は GTT 2 MB）。**VRAM を解放する目的では効果がない**
  （内蔵 GPU の VRAM は BIOS が固定した分で、システム RAM へ戻らない）。モニタは接続なし。
- RAM: 表示まわり（gdm・gnome-shell・Xwayland・ibus・evolution・tracker・gvfs・xdg-desktop-portal など）の PSS/RSS 合計は約 1.1 GB
  （gnome-shell 約 94 MB、evolution 群・tracker・ibus が各 15〜30 MB）。全体 94 GB に対して約 1.2 %。**効果は小さい**が、
  LLM を RAM に寄せる運用では数 GB 単位の判断の邪魔にならない程度に確実に戻る。

### 方式の比較
| 方式 | 戻る RAM（実測の見込み） | AONEXIS・SSH・Tailscale・podman・ランタイム | 戻す手間 | 権限 |
|---|---|---|---|---|
| (a) `systemctl isolate multi-user.target`（戻すのは `graphical.target`） | 約 1.1 GB | **手で起こした他の system unit まで止まる**（systemd の man は isolate を「dangerous」と明記）。linger があれば利用者の unit は残る | isolate graphical | root |
| (b) `systemctl stop gdm`（戻すのは `start gdm`） | 約 1.1 GB（(a) と同じ） | gdm と画面のセッションだけ。ほかは止まらない。linger が前提 | start gdm → 自動ログインで戻る。再起動でも戻る | root |
| (c) `loginctl terminate-session`（利用者のセッションだけ閉じる） | 約 0.9 GB（gdm 本体・greeter が残る） | 止まらない | greeter でのログインが要る（画面の前に行く）。自動ログインは再起動まで働かない | 自分のセッションは不要 |
| (d) 画面を消すだけ（DPMS） | **0**（RAM は減らない） | 影響なし | 触るだけで戻る | 不要 |

採用は **(b)**。(a) と同じ RAM が戻り、爆発半径が gdm だけ。(c) は戻すのに画面の前へ行く必要があり、利用者が画面の前にいない運用に合わない。
(d) は RAM が戻らず目的に合わない。`set-default` は使わない（再起動後も切れたままになり、戻せなくなる）。(b) は再起動すれば graphical.target のまま表示が戻る。

出典: [systemctl の man（isolate は「dangerous」・set-default）](https://www.freedesktop.org/software/systemd/man/latest/systemctl.html)、
コミュニティの手順（[linuxconfig: Ubuntu 22.04 で GUI を切る・入れる](https://linuxconfig.org/?p=13133)、[Radxa docs: 自動スリープを切ってから isolate](https://docs.radxa.com/en/orion/o6/system-use/no-display)）は
isolate／set-default を案内する。(b) の `stop gdm` を直接裏づける出典は見つからなかったため、実機では切り替えず、命令の組み立てと許可の判定を模擬で試験し、
最初の実機の切り替えは利用者が画面の前にいない状態でなく、Web から戻せることを確かめて行う（下記）。

### 実装
- `backend/app/display_power/`（`service.py`・`router.py`）: `GET/PUT /api/v1/settings/display`（settings.manage・監査 `display.enable|disable`）。
  状態（入・切・RAM・VRAM・補助の準備・linger）を返し、切る前に補助の準備と linger を確かめ、切った後に状態を確かめ、切れなければ自動で戻す。
- `helper/control-deck-hw-helper.py` の `display on|off`: OS が決めているディスプレイマネージャ（display-manager.service の本名）が許可リスト（gdm・gdm3・lightdm・sddm）にあるときに start/stop だけ。
  isolate・set-default・任意の unit は受け付けない。
- `deploy/sudoers/control-deck-hw-helper.in` に 2 行（`display on`・`display off` を完全一致で）。
- 画面: 設定 → 機能と拡張 →「画面表示（RAM の解放）」。補助が未設定なら案内を出し、スイッチは押せない。

### 利用者が一度だけ行う設定
既存の特権補助（ファン・GPU・リモートデスクトップと同じ仕組み）の更新です。この PC のターミナルで本番の checkout（または main を取り込んだ作業場）から:

```
./deck.sh service
```

これで `/usr/local/libexec/control-deck-hw-helper` が更新され、`/etc/sudoers.d/control-deck-hw-helper`（visudo で検証してから設置）に次の 2 行が増えます（USER は AONEXIS の利用者）:

```
USER ALL=(root) NOPASSWD: /usr/local/libexec/control-deck-hw-helper display on
USER ALL=(root) NOPASSWD: /usr/local/libexec/control-deck-hw-helper display off
```

理由: gdm の stop/start は root だけができる。`*` を使わず 2 つの完全一致にし、補助の中でも unit を許可リストに固定しているので、
この設定で許されるのは「gdm の入・切」だけ。Claude・担い手はこの設定を入れない（root の操作・/etc の変更をしない）。

### 戻せなくならないための決まり
- 切る前に linger（利用者の systemd がログアウト後も残る）を確かめる。無ければ断る（AONEXIS ごと止まるため）。
- 切った後に gdm の状態を確かめ、切りきれていなければ `display on` で戻す。入にする操作は linger の有無に関わらず通る。
- 切っても AONEXIS の Web・SSH・Tailscale は生きているので、Web の設定からいつでも入に戻せる。再起動でも戻る。
- gdm は自動ログインなので、入に戻すとデスクトップのセッションが新しく始まる（切る前に開いていたアプリは戻らない）。

## ② Files のデータディスクの根
- `files.mount_roots`（既定 `/data1tb`・`/data2tb`）。存在すれば許可ルートと開始位置（presets）に出る。無ければ出ない。使わないなら `[]`。
- 拒否（解決は symlink・`..` の後）:
  - **AONEXIS の data（`data_dir`）は読み書きとも丸ごと拒否**。DB・鍵・設定に加え、守る資料（knowledge の patents・standards）と
    Add-on の認証情報も data の中にあるため、個別の名前でなく data 全体で止める（名前の一覧は漏れる）。
    別に許した明示のルート（Add-on のライブラリ assets・設定の allowed_roots）の中だけは従来どおり通る。
  - **本番の checkout（`app-strata`・`app-latest`）は書き込みだけ拒否**（読むのは可）。書けると再起動・自動更新の後に任意のコードが動き、
    自動更新の差分も壊れる（~/.config/systemd を書き込み拒否にしているのと同じ理由）。読めると差分・ログの調べに役立つ。
  - 既存の拒否（~/.ssh・~/.claude・~/.keys など）は新しいルートでも変わらず効く。
- 試験: `backend/tests/test_files_data_roots.py`。
- 注意: `allowed_roots()` は models・knowledge の保存先の判定も使うため、これらの保存先に /data1tb・/data2tb の下も選べるようになる（data 内は上の拒否が別に効く）。
