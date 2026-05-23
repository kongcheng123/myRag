#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUNTIME_DIR="$SCRIPT_DIR/.web_runtime"
PID_FILE="$RUNTIME_DIR/web_api.pid"

stop_pid() {
    local pid="$1"
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
        kill "$pid"
        echo "已停止 Web 服务，PID: $pid"
        return 0
    fi
    return 1
}

if [[ -f "$PID_FILE" ]]; then
    PID="$(cat "$PID_FILE")"
    if stop_pid "$PID"; then
        rm -f "$PID_FILE"
        exit 0
    fi
    rm -f "$PID_FILE"
fi

FALLBACK_PIDS="$(pgrep -f "uvicorn web_api:app" || true)"
if [[ -n "$FALLBACK_PIDS" ]]; then
    while IFS= read -r pid; do
        [[ -n "$pid" ]] || continue
        stop_pid "$pid" || true
    done <<< "$FALLBACK_PIDS"
    rm -f "$PID_FILE"
    exit 0
fi

echo "未发现正在运行的 Web 服务。"