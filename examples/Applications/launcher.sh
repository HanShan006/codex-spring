#!/bin/bash
# 复制为 CodexSpring.app/Contents/MacOS/CodexSpring 后使用。
# 只放上游地址与模型名；API key 由 Codex 配置提供。
SPRING_DIR="${HOME}/codex-spring"
UPSTREAM="${CODEX_SPRING_UPSTREAM:-https://your-api.example.com}"
MODEL="${CODEX_SPRING_MODEL:-your-model-name}"
LOG_DIR="${HOME}/.codex/codex-spring"

mkdir -p "$LOG_DIR"
export CODEX_SPRING_UPSTREAM="$UPSTREAM"
export CODEX_SPRING_MODEL="$MODEL"
exec /usr/bin/python3 "${SPRING_DIR}/spring_proxy.py" --port 15721 \
  >> "${LOG_DIR}/proxy.log" 2>> "${LOG_DIR}/proxy.err.log"
