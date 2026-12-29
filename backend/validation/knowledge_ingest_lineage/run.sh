#!/usr/bin/env bash
# This harness is intentionally outside ordinary pytest testpaths.
set -euo pipefail
umask 077
here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
backend="$(cd -- "$here/../.." && pwd -P)"
if [[ -n "${PYTHON:-}" ]]; then
    python="$(command -v -- "$PYTHON")"
elif [[ -x "$backend/.venv/bin/python" ]]; then
    python="$backend/.venv/bin/python"
else
    python="$(command -v python3)"
fi
# Preserve venv symlink semantics: make the executable path absolute without
# resolving the executable itself. It must be a trusted installed interpreter.
python="$(cd -- "$(dirname -- "$python")" && pwd -P)/$(basename -- "$python")"
run_root="$(mktemp -d "${TMPDIR:-/tmp}/knowledge-lineage.XXXXXXXX")"
trap 'rm -rf -- "$run_root"' EXIT
for name in home tmp config cache state data; do mkdir -- "$run_root/$name"; done
cd -- "$backend"
env -i PATH=/usr/bin:/bin HOME="$run_root/home" TMPDIR="$run_root/tmp" \
    XDG_CONFIG_HOME="$run_root/config" XDG_CACHE_HOME="$run_root/cache" XDG_STATE_HOME="$run_root/state" \
    CONTROL_DECK_CONFIG="$run_root/config.yaml" CONTROL_DECK_DB_URL="sqlite:///$run_root/test.db" \
    CONTROL_DECK_NO_MACHINE_TASKS=1 CONTROL_DECK_NEWS_AUTO=0 CONTROL_DECK_RENDER_WORKERS=0 \
    PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 \
    "$python" -I -B "$here/guard.py" "$run_root" "$backend"
