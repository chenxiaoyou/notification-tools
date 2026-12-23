#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
PYTHON="${PYTHON:-/usr/bin/python3}"
if [ ! -x "$PYTHON" ]; then
  PYTHON="$(command -v python3)"
fi
mkdir -p logs

# cron 入口: ./run.sh --cron <任务> [参数...]
# 统一延迟 19 秒避开飞书整点限流, 并把输出追加到 logs/<任务>.log (超过 1MB 截断保留末尾)。
if [ "${1:-}" = "--cron" ]; then
  shift
  sleep "${CRON_DELAY:-19}"
  task="${1:-run}"
  log="logs/${task}.log"
  max_bytes="${LOG_MAX_BYTES:-1048576}"
  if [ -f "$log" ] && [ "$(wc -c < "$log")" -gt "$max_bytes" ]; then
    tail -n "${LOG_KEEP_LINES:-500}" "$log" > "$log.tmp" && mv "$log.tmp" "$log"
  fi
  exec "$PYTHON" notify.py "$@" >> "$log" 2>&1
fi

exec "$PYTHON" notify.py "$@"
