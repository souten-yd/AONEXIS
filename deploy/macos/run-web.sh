#!/bin/bash
# launchd から AONEXIS を起動する入口。使い方: run-web.sh <導入先>（install.sh が登録する）
# 環境は要るものだけを渡す（ログインシェルの設定や、ほかの Python・Node に左右されない）。
# CONTROL_DECK_SERVICE は launchd が付ける登録の名前。画面からの更新が、自分の常駐だけを起動し直すために使う。
set -euo pipefail
root="${1:?導入先を指定してください}"
repo="$(cd "$(dirname "$0")/../.." && pwd)"
umask 077
cd "$repo/backend"
exec env -i HOME="$HOME" USER="$(id -un)" LANG="${LANG:-ja_JP.UTF-8}" TMPDIR="${TMPDIR:-/tmp}" \
  PATH="$root/bin:/usr/bin:/bin:/usr/sbin:/sbin" PYTHONPYCACHEPREFIX="$root/cache/pycache" \
  CONTROL_DECK_CONFIG="$root/config/config.yaml" CONTROL_DECK_ROOT="$root" CONTROL_DECK_SERVICE="${XPC_SERVICE_NAME:-}" \
  "$root/venv/bin/python" -m app.server
