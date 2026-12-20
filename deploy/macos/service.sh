#!/bin/bash
# macOS の自動起動（launchd）。ログインした利用者の権限だけで動かし、管理者権限は使わない。
#   deploy/macos/service.sh install <名前> [--log-dir <フォルダ>] [--every <秒>] -- <実行ファイル（絶対パス）> [引数…]
#   deploy/macos/service.sh uninstall|restart|status <名前>
#   deploy/macos/service.sh print <名前> [--log-dir <フォルダ>] [--every <秒>] -- …   登録せず、設定の中身だけを出す
# 置くファイルは ~/Library/LaunchAgents/com.controldeck.<名前>.plist の 1 つだけ（uninstall で消える）。
# 落ちたら 10 秒以上あけて起動し直す。--every を付けると、常駐ではなくその間隔で 1 回ずつ流す。引数は plist に平文で残るので、鍵・パスワードを引数で渡さない。
set -euo pipefail

die() { echo "エラー: $*" >&2; exit 1; }
usage() { sed -n '2,5s/^# *//p' "$0" >&2; exit 2; }

[ "$(uname -s)" = Darwin ] || die "macOS 用です（Linux は ./deck.sh service）"
[ "$(id -u)" != 0 ] || die "root では動かしません"
[ $# -ge 2 ] || usage
action="$1" name="$2"; shift 2
[[ "$name" =~ ^[a-z][a-z0-9-]{0,30}$ ]] || die "名前は小文字の英数字と - だけです"
label="com.controldeck.$name"
domain="gui/$(id -u)"
plist="$HOME/Library/LaunchAgents/$label.plist"

loaded() { launchctl print "$domain/$label" >/dev/null 2>&1; }

stop() {
  loaded || return 0
  launchctl bootout "$domain/$label" 2>/dev/null || true
  for _ in $(seq 140); do loaded || return 0; sleep 0.5; done
  die "$label が止まりません"
}

write_plist() {  # 出力先 ログのフォルダ コマンド…
  local out="$1" logs="$2" index=0 arg; shift 2
  plutil -create xml1 "$out"
  plutil -insert Label -string "$label" "$out"
  plutil -insert ProgramArguments -array "$out"
  for arg in "$@"; do plutil -insert "ProgramArguments.$index" -string "$arg" "$out"; index=$((index + 1)); done
  plutil -insert RunAtLoad -bool true "$out"
  if [ -n "$every" ]; then plutil -insert StartInterval -integer "$every" "$out"
  else plutil -insert KeepAlive -bool true "$out"; fi
  plutil -insert ThrottleInterval -integer 10 "$out"
  plutil -insert ExitTimeOut -integer 60 "$out"          # 会話・DB を閉じる時間
  plutil -insert ProcessType -string Interactive "$out"  # 既定だと CPU と SSD を絞られる
  plutil -insert Umask -integer 63 "$out"                # 077
  plutil -insert StandardOutPath -string "$logs/$name.log" "$out"
  plutil -insert StandardErrorPath -string "$logs/$name.log" "$out"
}

case "$action" in
  install|print)
    logs="$HOME/Library/Logs/ControlDeck"
    every=""
    while [ "${1:-}" = --log-dir ] || [ "${1:-}" = --every ]; do
      [ $# -ge 2 ] || usage
      if [ "$1" = --log-dir ]; then logs="$2"; else every="$2"; fi
      shift 2
    done
    [[ -z "$every" || "$every" =~ ^[1-9][0-9]{1,5}$ ]] || die "--every は 10 以上の秒数です"
    [ "${1:-}" = -- ] || usage
    shift
    [ $# -ge 1 ] || usage
    case "$1" in /*) ;; *) die "実行ファイルは絶対パスで書きます: $1" ;; esac
    [ -x "$1" ] || die "実行できません: $1"
    case "$logs" in /*) ;; *) die "--log-dir は絶対パスで書きます" ;; esac
    tmp="$(mktemp "${TMPDIR:-/tmp}/controldeck-plist.XXXXXX")"
    trap 'rm -f "$tmp"' EXIT
    write_plist "$tmp" "$logs" "$@"
    if [ "$action" = print ]; then cat "$tmp"; exit 0; fi
    mkdir -p "$logs" "$(dirname "$plist")"
    [ -e "$logs/$name.log" ] || (umask 077; : > "$logs/$name.log")    # launchd に作らせると 644 になる
    stop
    install -m 600 "$tmp" "$plist"
    launchctl enable "$domain/$label"
    launchctl bootstrap "$domain" "$plist"
    echo "登録しました: $plist"
    ;;
  uninstall)
    stop
    rm -f "$plist"
    echo "外しました: $label"
    ;;
  restart)
    loaded || die "$label は登録されていません"
    launchctl kill SIGTERM "$domain/$label"    # kickstart -k は終わりの処理を待たない。止まれば KeepAlive が起動する
    ;;
  status)
    loaded || { echo "$label: 登録なし"; exit 1; }
    launchctl print "$domain/$label" | awk -v l="$label" '/^\tstate =/{s=$3} /^\tpid =/{p=$3} /^\truns =/{r=$3} END{print l ": " s " pid=" (p?p:"-") " 起動回数=" r}'
    ;;
  *) usage ;;
esac
