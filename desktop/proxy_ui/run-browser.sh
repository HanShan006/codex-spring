#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(dirname "$HERE")"
export PYTHONPATH="$ROOT${PYTHONPATH:+:$PYTHONPATH}"

# Browser mode uses only the Python standard library: no pywebview / pyobjc
# needed.  Still prefer an explicit PYTHON, then the active python3, then any
# known local interpreter that can run 3.9+.
pick_python() {
  local candidates=()
  [ -n "${PYTHON:-}" ] && candidates+=("$PYTHON")
  candidates+=("python3" "/opt/homebrew/bin/python3" "/usr/local/bin/python3")
  for c in "$HOME"/.workbuddy/binaries/python/versions/*/bin/python3; do
    [ -x "$c" ] && candidates+=("$c")
  done
  local c
  for c in "${candidates[@]}"; do
    command -v "$c" >/dev/null 2>&1 || [ -x "$c" ] || continue
    if "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1; then
      printf '%s' "$c"
      return 0
    fi
  done
  return 1
}

PY="$(pick_python || true)"
if [ -z "$PY" ]; then
  echo "错误：没有找到 Python 3.9+。" >&2
  echo "浏览器控制台需要 Python 3.9+（仅标准库，无需 pywebview）。" >&2
  exit 1
fi

echo "浏览器控制台：$($PY -c 'import sys; print(sys.executable)')"
exec "$PY" -m proxy_ui.http_host "$@"
