#!/usr/bin/env bash
# 抖音群聊采集 + 企业微信推送的 Linux 定时任务入口（供 cron 调用）。
#
# 环境变量可覆盖：
#   PYTHON_BIN   默认 <项目根>/.venv/bin/python
#   IM_AUTH_PATH dyclaw 凭据 json，默认 /home/ubuntu/.douyin_spider/im_auth.json
set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PY="${PYTHON_BIN:-$ROOT/.venv/bin/python}"
AUTH="${IM_AUTH_PATH:-/home/ubuntu/.douyin_spider/im_auth.json}"
DATA_DIR="$ROOT/datas/im"
LOG_DIR="$ROOT/datas/logs"
LOG_FILE="$LOG_DIR/im_cron.log"
ALERT_STAMP="$DATA_DIR/im_cron_last_alert"
mkdir -p "$DATA_DIR" "$LOG_DIR"

# 单实例锁，避免上一轮未跑完时重叠推送
exec 9>"$DATA_DIR/im_cron.lock"
flock -n 9 || { echo "[$(date '+%F %T')] 上一轮仍在运行，跳过本次" >> "$LOG_FILE"; exit 0; }

# 日志超过 10MB 时只保留末尾 2000 行
if [ -f "$LOG_FILE" ] && [ "$(stat -c%s "$LOG_FILE" 2>/dev/null || echo 0)" -gt 10485760 ]; then
  tail -n 2000 "$LOG_FILE" > "$LOG_FILE.tmp" && mv "$LOG_FILE.tmp" "$LOG_FILE"
fi

# 失败邮件告警：2 小时内最多发一封（防持续故障每 15 分钟刷屏）
alert_once() {
  local msg="$1"
  if [ ! -f "$ALERT_STAMP" ] || [ -n "$(find "$ALERT_STAMP" -mmin +120 2>/dev/null)" ]; then
    touch "$ALERT_STAMP"
    "$PY" scripts/notify.py --text "$msg" || echo "[告警] notify.py 发送失败"
  else
    echo "[$(date '+%F %T')] 告警冷却中（2小时内已发过告警邮件），本次不再重复发送"
  fi
}

{
  echo "===== $(date '+%F %T %Z') 开始 ====="
  c_out=$("$PY" scripts/collect_im.py --auth "$AUTH" 2>&1)
  c_rc=$?
  echo "$c_out"
  if [ "$c_rc" -ne 0 ] || ! echo "$c_out" | tail -n 1 | grep -q '"ok": *true'; then
    reason=$(echo "$c_out" | tail -n 3 | tr '\n' ' ' | cut -c1-240)
    echo "[$(date '+%F %T')] 采集失败（不推送、不自动重登）：$reason"
    alert_once "⚠️ 抖音群聊采集失败：$reason（凭据可能已失效或接口异常）"
    exit 1
  fi

  p_out=$("$PY" scripts/push_im.py 2>&1)
  p_rc=$?
  echo "$p_out"
  if [ "$p_rc" -ne 0 ] || ! echo "$p_out" | tail -n 1 | grep -q '"ok": *true'; then
    reason=$(echo "$p_out" | tail -n 5 | tr '\n' ' ' | cut -c1-240)
    alert_once "⚠️ 群聊推送失败：$reason"
    exit 1
  fi
} >> "$LOG_FILE" 2>&1
