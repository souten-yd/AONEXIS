#!/bin/bash
# macOS の自動起動（launchd）のログの大きさを抑える。大きくなったものを圧縮して世代を残し、元を空にする。
#   deploy/macos/rotate-logs.sh <フォルダ> [上限 MB（既定 20）] [残す世代（既定 5）]
# launchd はログを追記で開いたままにするので、ファイルを動かさず、写してから空にする（写してから空にするまでの
# 一瞬に書かれた行は失われる）。見るのは直下の *.log だけ。
set -euo pipefail
umask 077
dir="${1:-}" limit="${2:-20}" keep="${3:-5}"
[[ -n "$dir" && "$limit" =~ ^[1-9][0-9]{0,4}$ && "$keep" =~ ^[1-9][0-9]?$ ]] || { sed -n '3s/^# *//p' "$0" >&2; exit 2; }
[ -d "$dir" ] || exit 0
for log in "$dir"/*.log; do
  [ -f "$log" ] && [ ! -L "$log" ] || continue
  [ "$(stat -f %z "$log")" -gt $((limit * 1024 * 1024)) ] || continue
  # 書けたことを確かめてから古い世代をずらす（ディスクが一杯のときに、元も世代も失わない）
  tmp="$log.tmp"
  if ! gzip -c "$log" > "$tmp"; then rm -f "$tmp"; echo "圧縮できません: $log" >&2; continue; fi
  : > "$log"
  for ((n = keep - 1; n >= 1; n--)); do [ ! -f "$log.$n.gz" ] || mv -f "$log.$n.gz" "$log.$((n + 1)).gz"; done
  mv -f "$tmp" "$log.1.gz"
done
