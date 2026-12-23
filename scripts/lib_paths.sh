#!/usr/bin/env bash
# backup/restore 共通: リポジトリルートと data_dir を解決する。
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV="$REPO_ROOT/.venv"
CONFIG="$REPO_ROOT/config/config.yaml"
# Mac の導入先（deploy/macos/install.sh の既定）。別の場所なら CONTROL_DECK_ROOT で指定する。venv と設定はソースの外にある
[ "$(uname -s)" != Darwin ] || CONTROL_DECK_ROOT="${CONTROL_DECK_ROOT:-$HOME/ControlDeck}"
if [ -n "${CONTROL_DECK_ROOT:-}" ]; then
  export CONTROL_DECK_ROOT CONTROL_DECK_CONFIG="${CONTROL_DECK_CONFIG:-$CONTROL_DECK_ROOT/config/config.yaml}"
  VENV="$CONTROL_DECK_ROOT/venv"
  CONFIG="$CONTROL_DECK_CONFIG"
fi
# 動いている本体から呼ばれたときは、本体と同じ Python を使う（置き場所が既定と違っても動く）
VENV="${CONTROL_DECK_VENV:-$VENV}"

resolve_data_dir() {
  # 導入先が決まっているときは、読めなければ止める（既定の場所へ落とすと、別の場所を写したり上書きしたりして「完了」と出る）
  if [ -n "${CONTROL_DECK_ROOT:-}" ]; then
    [ -x "$VENV/bin/python" ] || { echo "AONEXIS の導入先が見つかりません: ${CONTROL_DECK_ROOT}（別の場所なら CONTROL_DECK_ROOT で指定してください）" >&2; return 1; }
    [ -f "$CONFIG" ] || { echo "設定がありません: $CONFIG" >&2; return 1; }
    (cd "$REPO_ROOT/backend" && "$VENV/bin/python" -c "from app.config import data_dir; print(data_dir())") && return
    echo "設定を読めません: $CONFIG" >&2
    return 1
  fi
  # config.py の解決ロジックを利用して正確な data_dir を得る
  if [ -x "$VENV/bin/python" ]; then
    (cd "$REPO_ROOT/backend" && CONTROL_DECK_CONFIG="${CONTROL_DECK_CONFIG:-$REPO_ROOT/config/config.yaml}" \
      "$VENV/bin/python" -c "from app.config import data_dir; print(data_dir())" 2>/dev/null) && return
  fi
  echo "$HOME/.local/share/control-deck"
}
