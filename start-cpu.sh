#!/usr/bin/env bash
# KnowMCP 快捷启动（Linux / macOS）
set -euo pipefail
cd "$(dirname "$0")"

if [ -x ".venv/bin/python" ]; then
  PY=".venv/bin/python"
elif [ -x ".venv/Scripts/python.exe" ]; then
  PY=".venv/Scripts/python.exe"
else
  # 默认 embedder 为 llama-cpp GGUF，需 Python 3.11/3.12（llama-cpp-python 暂无 3.13+ wheel）
  PY_SYS="$(command -v python3.12 || command -v python3 || command -v python)"
  echo "[1/3] 创建虚拟环境 .venv (${PY_SYS}) ..."
  "$PY_SYS" -m venv .venv
  PY=".venv/bin/python"
  echo "[2/3] 安装依赖（首次较慢，请耐心等待）..."
  "$PY" -m pip install --upgrade pip
  "$PY" -m pip install -e '.[all]'
  echo "     安装 llama-cpp-python（默认 GGUF embedder）..."
  "$PY" -m pip install llama-cpp-python --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cpu || \
    echo "WARN: llama-cpp-python 安装失败，请在 .env 改用零依赖回退 bge-base-zh-v1.5"
fi

if [ ! -f .env ]; then
  cp .env.example .env
  echo "[2/3] 已从 .env.example 生成 .env"
fi

MCP_HOST="$(grep -E '^\s*KNOWMCP_SERVER__HOST' .env | tail -1 | cut -d= -f2 | tr -d ' \r' || true)"
MCP_PORT="$(grep -E '^\s*KNOWMCP_SERVER__PORT' .env | tail -1 | cut -d= -f2 | tr -d ' \r' || true)"
UI_ENABLED="$(grep -E '^\s*KNOWMCP_UI__ENABLED' .env | tail -1 | cut -d= -f2 | tr -d ' \r' || true)"
UI_HOST="$(grep -E '^\s*KNOWMCP_UI__HOST' .env | tail -1 | cut -d= -f2 | tr -d ' \r' || true)"
UI_PORT="$(grep -E '^\s*KNOWMCP_UI__PORT' .env | tail -1 | cut -d= -f2 | tr -d ' \r' || true)"
MCP_HOST="${MCP_HOST:-127.0.0.1}"
MCP_PORT="${MCP_PORT:-8001}"
UI_ENABLED="${UI_ENABLED:-false}"
UI_HOST="${UI_HOST:-127.0.0.1}"
UI_PORT="${UI_PORT:-8002}"

# 控制台默认与 MCP 同端口（挂在 MCP 根路径 /）；UI__ENABLED=true 时用独立端口。
if [ "$UI_ENABLED" = "true" ]; then
  CONSOLE_URL="http://${UI_HOST}:${UI_PORT}"
else
  case "$MCP_HOST" in 0.0.0.0|::|"") BROWSE_HOST="127.0.0.1" ;; *) BROWSE_HOST="$MCP_HOST" ;; esac
  CONSOLE_URL="http://${BROWSE_HOST}:${MCP_PORT}/"
fi

echo "[3/3] 启动 KnowMCP（按 Ctrl+C 停止）"
echo "  MCP     : http://localhost:${MCP_PORT}/sse"
echo "  Console : ${CONSOLE_URL}"
echo

if command -v xdg-open >/dev/null 2>&1; then
  ( sleep 3; xdg-open "$CONSOLE_URL" >/dev/null 2>&1 || true ) &
elif command -v open >/dev/null 2>&1; then
  ( sleep 3; open "$CONSOLE_URL" >/dev/null 2>&1 || true ) &
fi

# 分发包内置模型缓存：检测到 models/hf 时离线加载
if [ -d "models/hf" ]; then
  export HF_HOME="$(cd models/hf && pwd)"
  export HF_HUB_OFFLINE=1
  echo "使用内置模型缓存：${HF_HOME}"
fi

exec "$PY" -m knowmcp.server
