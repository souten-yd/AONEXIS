#!/bin/bash
# Mac のアプリ AONEXIS.app を組む（専用の窓とメニューバー。サーバ本体は含まず、launchd で動いている物を開く・操作する）。
#   deploy/macos/build-app.sh <出力先のフォルダ> [--port <番号>] [--name <自動起動の名前>]
# 要る物: Xcode か Command Line Tools（swiftc）。署名はこの Mac の中だけで使える形（ad-hoc）で、Apple ID は要らない。
set -euo pipefail

die() { echo "エラー: $*" >&2; exit 1; }
usage() { sed -n '3s/^# *//p' "$0" >&2; exit 2; }
[ "$(uname -s)" = Darwin ] || die "macOS 用です"
[ $# -ge 1 ] || usage
out="$1" port=8765 name=web; shift
while [ $# -gt 0 ]; do
  [ $# -ge 2 ] || usage
  case "$1" in --port) port="$2" ;; --name) name="$2" ;; *) usage ;; esac
  shift 2
done
case "$out" in /*) ;; *) die "出力先は絶対パスで書きます" ;; esac
[[ "$port" =~ ^[1-9][0-9]{1,4}$ && "$port" -le 65535 ]] || die "--port が正しくありません"
[[ "$name" =~ ^[a-z][a-z0-9-]{0,30}$ ]] || die "--name は小文字の英数字と - だけです"
xcode-select -p >/dev/null 2>&1 || die "Xcode か Command Line Tools がありません"

here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
mkdir -p "$out"
work="$(mktemp -d "$out/.controldeck-app.XXXXXX")"
trap 'rm -rf "$work"' EXIT
app="$work/AONEXIS.app"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources" "$work/icon.iconset" "$work/cache"

xcrun swiftc -O -parse-as-library -swift-version 5 -enable-bare-slash-regex -target arm64-apple-macos14.0 -module-cache-path "$work/cache" \
  -o "$app/Contents/MacOS/AONEXIS" "$here"/app/*.swift || die "組み立てに失敗しました"
xcrun strip -S -x "$app/Contents/MacOS/AONEXIS"

icon="$repo/frontend/public/icon-512.png"
for size in 16 32 128 256 512; do
  sips -z "$size" "$size" "$icon" --out "$work/icon.iconset/icon_${size}x${size}.png" >/dev/null
  [ "$size" = 512 ] || sips -z "$((size * 2))" "$((size * 2))" "$icon" --out "$work/icon.iconset/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil -c icns -o "$app/Contents/Resources/AppIcon.icns" "$work/icon.iconset"

plist="$app/Contents/Info.plist"
plutil -create xml1 "$plist"
put() { plutil -insert "$1" "$2" "$3" "$plist"; }
put CFBundleIdentifier -string com.controldeck.mac      # 旧名のまま（変えるとログインの保存場所が変わる）
put CFBundleName -string AONEXIS
put CFBundleDisplayName -string AONEXIS
put CFBundleExecutable -string AONEXIS
put CFBundlePackageType -string APPL
put CFBundleIconFile -string AppIcon
put CFBundleShortVersionString -string 1.0
put CFBundleVersion -string 1
put CFBundleDevelopmentRegion -string ja
put CFBundleLocalizations -json '["ja"]'
put LSMinimumSystemVersion -string 14.0
put LSApplicationCategoryType -string public.app-category.developer-tools
put NSHighResolutionCapable -bool true
put NSMicrophoneUsageDescription -string "音声でメッセージを入力するために使います。録音は自分の AONEXIS サーバにだけ送ります。"
put NSAppTransportSecurity -json '{"NSAllowsLocalNetworking": true}'
put CDServerURL -string "http://127.0.0.1:$port"
put CDServiceName -string "$name"
codesign --force --sign - "$app" 2>/dev/null

rm -rf "$out/AONEXIS.app"
mv "$app" "$out/AONEXIS.app"
# 改名前に作った ControlDeck.app は、このスクリプトが作った物（同じ識別子）なら片付ける
old="$out/ControlDeck.app/Contents/Info.plist"
[ -f "$old" ] && [ "$(plutil -extract CFBundleIdentifier raw "$old" 2>/dev/null)" = com.controldeck.mac ] && rm -rf "$out/ControlDeck.app"
echo "$out/AONEXIS.app"
