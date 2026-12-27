# AONEXIS どうしを 6 桁でつなぐ

手元の AONEXIS（司令塔。Mac など）から、別の機械の AONEXIS（推論 PC など）を使えるようにする。相手に代理（ControlDeckNode）は要らない。

言葉: **相手** = 使わせる機械（推論 PC）。**手元** = 使う機械（司令塔）。

## つなぐ

1. **相手の画面**で、設定 › 別の機械 ›「ほかの AONEXIS につながせる」を開き、「自分の機械に全部使わせる」のまま「つなぐ」を押す。6 桁の番号が出る（10 分）。
   使わせる物を絞るときは「選んで使わせる」。何も選ばなければ、モデルだけを使える。
   「全部」には、相手のファイル・プロジェクト・会話をそのまま使うこと（`docs/one-desk.md`）も入る。許した置き場のファイルの読み書きと、端末まで使えるので、自分の機械にだけつなぐ。
2. **手元の画面**で、設定 › 別の機械 ›「機械を追加」を押し、相手を選ぶ。6 桁を入れて「自分の機械としてつなぐ」を押す。

「○○ につながりました」と出たら終わり。モデル・貸し借りの許可・起こし方まで入っている。何をどの機械で動かすかは、設定 › 仕事の配り方で決める。

- 相手が一覧に出ないときは「宛先を足す」に、相手の Tailscale の住所（`100.64.0.5` の形）か、`https://` で始まる住所を入れる。
- 「許可されていない宛先」と出るときは、手元の `config.yaml` に、つないでよい範囲を書いて起動し直す。
  ```yaml
  egress:
    lan_allowed_hosts: ["100.64.0.0/10"]     # Tailscale の住所。https の名前でつなぐときは、その名前も書く
  ```
- 前に手で登録した同じ機械は、もう一度つなぐと鍵と許可だけが入れ替わる。名前・使い方・起こし方の設定は残る。
- 2 台の版が違っても、つながる。ただし、相手のファイル・プロジェクト・会話だけは、両方が同じ版になるまで開けない（「版が違います」と出る）。
- 代理でもうつないである機械は、そのまま使える（「登録済み（代理でつながっています）」と出る）。

**やめる**: 相手の「ほかの機械へ貸す」で「取り消す」。手元からは使えなくなる。手元の登録は、別の機械の一覧の「削除」で消す（相手の許可は残るので、相手でも取り消す）。

## 眠らせる・電源を切る

相手で「電源」を使わせると、手元の「⋯」から眠らせる・電源を切ることができる。「使っていないとき」に自動で止めることもできる（エキスパート。起こし方を選んだ機械だけ）。
相手をだれかが使っている間（画面の前の人・端末・生成・Job・貸し出し）は止めない。再起動は頼めない。

「相手の OS が許していません」と出たら、相手の機械で 1 回だけ許す。AONEXIS は、自分で権限を広げない。

- **Linux**（polkit 0.106 以降）: `/etc/polkit-1/rules.d/50-aonexis-power.rules` を管理者の権限で作る。`aonexis` は、AONEXIS を動かしている利用者の名前にする。
  ```js
  polkit.addRule(function (action, subject) {
    if (["org.freedesktop.login1.suspend", "org.freedesktop.login1.power-off"].indexOf(action.id) >= 0 && subject.user == "aonexis")
      return polkit.Result.YES;
  });
  ```
  確かめるのは `busctl call org.freedesktop.login1 /org/freedesktop/login1 org.freedesktop.login1.Manager CanSuspend`（AONEXIS の利用者で。`"yes"` なら使える）。手元で「今すぐ確認」を押すと、画面も変わる。
- **Mac**: 眠らせるのに設定は要らない。電源を切るのは、初めての時にその Mac の画面で「System Events」の操作を許す。

## 仕組み

相手の口（`link/router.py`）。鍵なしで受けるのは、この 2 つだけ。

| 口 | 中身 |
|---|---|
| `GET /api/v1/link/info` | `{schema: "aonexis-link/1", name, os, version, open}`。窓が閉じていても、これだけは答える |
| `POST /api/v1/link/pair` `{code, name, instance_id}` | 番号が合えば `{…info, api_key, secret, borrower_id, network}` |

- `api_key` は、この相手だけのゲートウェイの鍵（`cdk-….link`）。全体で共通の鍵は渡さない。`secret` は貸し借りの秘密の値で、許可の行はもう許可済み（`docs/addon-lending.md`。二つ目の許可の仕組みは無い）。鍵は許可の行に付くので、取り消すと両方が使えなくなる。
- `network` は起こすのに要る値（有線の MAC・broadcast）と `can_suspend`・`can_poweroff`。形は代理の物と同じ（`node_pair.sanitize_network`）。
- 使わせる物は `lending.PERMITS`（`teams`・`work`・`desk`・`power`）と Add-on。

手元の順（`link/join.py`。画面からは `POST /api/v1/inference-nodes/pair/link`）:
番号を送る → 登録する（自分の機械・起こし方）→ 許可を記録する → `PUT /api/v1/llm/v1/lend/borrowers/me` で「登録を終えた」と知らせる。
相手の許可は、この知らせが届くまで 2 分の仮の物。届くと本物になり、同じ機械の前の許可が片づく。

電源は `POST /api/v1/llm/v1/lend/power` `{action: "suspend" | "poweroff"}`（`power/lent.py`）。

## 守り

- 番号と鍵が見える道では受けない・送らない。通すのは、この機械の中・Tailscale・https だけ。見分け方は `docs/security-model.md`。
- 番号は 1 回きり・10 分・間違い 5 回まで。相手の住所ごとに 1 分 10 回まで。番号が見えるのは、出した管理者の画面だけ。
- 鍵と秘密の値は、相手はハッシュだけを持ち、手元は暗号化して保存する。画面・ログ・監査・エラーには出さない。
- 「自分の機械」（守る資料も渡せる相手）になるのは、「自分の機械としてつなぐ」を押したときだけ。
- 許可した管理者が無効になると、鍵も貸し出しも止まる。

## 失敗の形

本文は `{"detail": {"code", "message"}}`。手元の画面には message がそのまま出る（手元の口は見出し `X-Pair-Code` に code）。

| code | いつ | どうするか |
|---|---|---|
| `link_insecure` | 家の LAN の平文 | Tailscale か https の住所を使う |
| `window_closed` | 番号が出ていない・使った後・期限切れ | 相手で「つなぐ」を押し直す |
| `bad_code` | 番号違い。5 回で窓が閉じる | 相手の画面の番号を確かめる |
| `too_many_tries` | 続けて試しすぎ | 1 分待つ |
| `link_unsupported` | 相手の AONEXIS が古い | 相手を更新する |
| `confirm_failed`・`register_failed` | 途中で切れた・登録できない | どちらにも残っていない。新しい番号でやり直す |
| `power_not_lent`・`power_not_allowed`・`in_use` | 電源を任されていない・OS が許していない・使用中 | 上の「眠らせる・電源を切る」 |

残ることが 1 つある。「登録を終えた」が相手に届いた直後に通信が切れ、やめる知らせも届かないと、相手の「ほかの機械へ貸す」に許可の行だけが残る。鍵は手元に残っていないので使えないが、相手の画面で「取り消す」。
