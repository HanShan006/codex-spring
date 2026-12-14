#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(dirname "$HERE")"
export PYTHONPATH="$ROOT${PYTHONPATH:+:$PYTHONPATH}"

# 挑选一个装了 pywebview 的 Python 解释器。
# 顺序：显式 PYTHON 环境变量 > 当前环境 python3 > 本机已装好的回退解释器。
pick_python() {
  local candidates=()
  [ -n "${PYTHON:-}" ] && candidates+=("$PYTHON")
  candidates+=("python3")

  # WorkBuddy 内置 Python（本机 pywebview 装在这里），按版本倒序探测
  for c in "$HOME"/.workbuddy/binaries/python/versions/*/bin/python3; do
    [ -x "$c" ] && candidates+=("$c")
  done
  candidates+=("/opt/homebrew/bin/python3" "/usr/local/bin/python3")

  local c
  for c in "${candidates[@]}"; do
    command -v "$c" >/dev/null 2>&1 || [ -x "$c" ] || continue
    if "$c" -c 'import webview' >/dev/null 2>&1; then
      printf '%s' "$c"
      return 0
    fi
  done
  return 1
}

PY="$(pick_python || true)"
if [ -z "$PY" ]; then
  echo "错误：没有找到安装了 pywebview 的 Python 解释器。" >&2
  echo "请在你要使用的环境里执行：" >&2
  echo "  python3 -m pip install pywebview" >&2
  echo "macOS 若需要原生窗口，再执行：" >&2
  echo "  python3 -m pip install pyobjc" >&2
  echo "或者用 PYTHON=/path/to/python 指定解释器后重跑本脚本。" >&2
  exit 1
fi

echo "使用 Python: $PY ($($PY -c 'import sys; print(sys.executable)'))"
exec "$PY" -m proxy_ui.main "$@"
