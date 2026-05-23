#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_PATH="${VENV_PATH:-$SCRIPT_DIR/../rag_venv}"
RUNTIME_DIR="$SCRIPT_DIR/.web_runtime"
PID_FILE="$RUNTIME_DIR/web_api.pid"
LOG_FILE="$RUNTIME_DIR/web_api.log"
HOST="${WEB_HOST:-0.0.0.0}"
PORT="${WEB_PORT:-8000}"

mkdir -p "$RUNTIME_DIR"

if [[ -f "$PID_FILE" ]]; then
    EXISTING_PID="$(cat "$PID_FILE")"
    if [[ -n "$EXISTING_PID" ]] && kill -0 "$EXISTING_PID" 2>/dev/null; then
        echo "Web 服务已经在运行，PID: $EXISTING_PID"
        echo "访问地址: http://127.0.0.1:$PORT/"
        echo "日志文件: $LOG_FILE"
        exit 0
    fi
    rm -f "$PID_FILE"
fi

if [[ ! -f "$VENV_PATH/bin/activate" ]]; then
    echo "未找到虚拟环境: $VENV_PATH"
    exit 1
fi

if [[ ! -f "$SCRIPT_DIR/frontend/dist/index.html" ]]; then
    echo "未找到前端构建产物: $SCRIPT_DIR/frontend/dist/index.html"
    echo "请先执行: cd $SCRIPT_DIR/frontend && npm install && npm run build"
    exit 1
fi

source "$VENV_PATH/bin/activate"
cd "$SCRIPT_DIR"

nohup python -m uvicorn web_api:app --host "$HOST" --port "$PORT" >"$LOG_FILE" 2>&1 &
SERVER_PID=$!

if ! kill -0 "$SERVER_PID" 2>/dev/null; then
    rm -f "$PID_FILE"
    echo "Web 服务启动失败，请检查日志: $LOG_FILE"
    exit 1
fi

echo "$SERVER_PID" > "$PID_FILE"

if ! python - <<PY
import sys
import time
import urllib.request

url = "http://127.0.0.1:$PORT/api/health"
deadline = time.time() + 15

while time.time() < deadline:
    try:
        with urllib.request.urlopen(url, timeout=2) as response:
            if response.status == 200:
                sys.exit(0)
    except Exception:
        pass
    time.sleep(0.2)

sys.exit(1)
PY
then
    kill "$SERVER_PID" 2>/dev/null || true
    rm -f "$PID_FILE"
    echo "Web 服务未能在预期时间内完成启动，请检查日志: $LOG_FILE"
    exit 1
fi

echo "Web 服务已启动"
echo "PID: $SERVER_PID"
echo "访问地址: http://127.0.0.1:$PORT/"
echo "PID 文件: $PID_FILE"
echo "日志文件: $LOG_FILE"