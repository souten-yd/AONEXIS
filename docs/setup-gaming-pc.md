# ゲームをする PC に入れる（貸す専用の形 ＋ 番人）

Steam の PC を、空いている間だけ司令塔（Mac など）へ貸すための入れ方。ゲームか配信が始まると AONEXIS とモデルを落とし、終わると自分で戻る。
仕組みは `design-one-code.md`。ふつうの Linux の PC では、1 の代わりに `./deck.sh service` だけでよい（足りない物は apt で入る）。

**SteamOS の実機ではまだ試していない。** 確かめたのは、Ubuntu の上で apt・sudo・Node.js を使えなくし、ホームの下だけで 2〜6 を通した所まで（systemd は作り物）。
実機で初めて分かる事は最後の表にある。

## 1. 用意（取得が要るのはここだけ）
root も `steamos-readonly disable` も要らない。全部ホームに置くので、OS の更新で消えない。
```bash
git clone https://github.com/souten-yd/AONEXIS.git ~/AONEXIS && cd ~/AONEXIS
uv venv --seed --python 3.12 .venv      # uv は https://docs.astral.sh/uv/ の手順で ~/.local/bin に入れる
```
`.venv` が先にあれば、`deck.sh` は OS の Python を使わない。`git` が無ければ、別の機械で clone した物を `.git` ごと写す（更新に git が要る）。

## 2. 設定（`config/config.yaml`）
```yaml
server: {host: 0.0.0.0, port: 8765, form: lend}      # つなぐ道は Tailscale。家の LAN の平文では、番号と鍵を受け付けない
guard: {enabled: true}
data_dir: ~/.local/share/control-deck
```
Steam を通さないゲームは `guard.extra_game_patterns`、ゲームと数えたくない物は `guard.ignore_app_ids` に書く。

## 3. 起こす
```bash
./deck.sh service          # Python の部品を入れ、利用者の systemd に登録する。画面は組み立てない
./deck.sh admin <名前>
```
ログアウトの後・ゲームモードでも動くように linger も付ける（許されなければ警告が出る。`loginctl enable-linger` を 1 度だけ）。

## 4. 司令塔とつなぐ
この機械に画面は無いので、番号は端末に出す。
```bash
cd backend && ../.venv/bin/python -m app.cli link-code <名前>              # 全部を使わせる
cd backend && ../.venv/bin/python -m app.cli link-code <名前> --without desk power      # 画面の操作と電源は使わせない
```
出た 6 桁を、司令塔の「設定 › 別の機械 › 機械を追加」に、この機械の Tailscale の住所と一緒に入れる（`connect-machines.md`）。

## 5. ふだん
| したい事 | 命令 |
|---|---|
| 今の様子（ゲーム中か・最後の明け渡しの秒数） | `./deck.sh guard` |
| しばらく使わせない・元に戻す | `./deck.sh guard off`・`./deck.sh guard on` |
| 記録を見る | `journalctl --user -u control-deck-web`（番人の行は「番人:」で始まる） |
| 番人をやめる | `guard.enabled: false` にして `./deck.sh start` |

司令塔には「使用中（ゲーム中）」と出て、新しい仕事は回らない。走っていた仕事は「ゲーム中」という理由つきで返る。モデルは、戻った後に頼まれてから読み込む。

## 6. 更新と、元に戻す
- **更新**: ほかの機械と同じ公式の Release を、自分で見つけて入れる（5 分ごと。既定で入）。画面を組み立てないので Node.js は要らない。
  ゲーム中は AONEXIS が落ちているので始まらず、更新の途中でゲームが始まったら、確認を終わるまで待つ。
- **前の版へ**: 新しい版が起きなければ、更新の側が前の版へ戻す。その後でも 10 分に 3 回落ちたら、最後に 10 分以上動いた版へ番人が戻し、同じ版は自動では入れ直さない。
  手で変えた所があるとき・DB の形が変わった版では戻さない（どちらも記録に出る）。
- **やめる**: `./deck.sh stop && systemctl --user disable control-deck-web`。データと鍵は残る。
- **ControlDeckNode へ戻す**: 上の「やめる」の後で、元の常駐を起こす。設定・鍵・モデルには触っていないので、司令塔で元の機械を選び直すだけ。
  2 つを一緒に動かさない（どちらもゲームの明け渡しをするので、GPU を取り合う）。

## 実機で確かめる事
| 確かめる事 | 見方 |
|---|---|
| Python の部品（`cryptography`・`psutil` など）が、組み立てなしで入るか | 3 が通るか |
| linger が付くか・OS の更新の後も残るか | `loginctl show-user $USER -p Linger` |
| ゲームモードでも、利用者の systemd が続くか | ゲームモードで司令塔から見えるか |
| 本物のゲームが `reaper SteamLaunch AppId=…` で見えるか | ゲームを始めて `./deck.sh guard` が `gaming` になるか |
| モデルを読み込んだ状態で、2 秒以内に GPU のメモリが空くか | `last_yield` の秒と、GPU のメモリ |
| 凍らせた端末（tmux）が、終わった後に続くか | 作業中の CLI を置いてゲームを始め、終える |
| 眠りから戻った後に、番人が続くか | 眠らせて起こし、司令塔から見る |
