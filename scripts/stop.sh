#!/usr/bin/env bash
# GachaForge Linux 停止脚本（幂等）
#
# 背景：start.sh 用 systemd-run --collect 起的临时单元，在进程退出后会被
# systemd 自动清理（LoadState=not-found）。此时再执行
#   systemctl --user stop gachaforge-comfyui-8188
# 会报 "Unit ... not loaded"，其实服务早就停了。本脚本先判断单元是否还在，
# 再兜底清理残留进程并校验端口，重复执行不会报错。
#
# 用法：bash scripts/stop.sh
# 不会碰别的 GPU 进程（例如 seethrough 的 python），只匹配自己的命令行。
set -uo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || exit 1

ok()   { echo "[stop] $*"; }
warn() { echo "[stop][WARN] $*"; }

stop_unit() {
  local unit="$1"
  local state
  state="$(systemctl --user show "$unit" -p LoadState --value 2>/dev/null || true)"
  if [ "$state" = "loaded" ]; then
    systemctl --user stop "$unit" && ok "stopped $unit" || warn "failed to stop $unit"
  else
    ok "$unit not loaded - already stopped"
  fi
}

# 端口从 .env 读，和 start.sh 保持同一口径
APP_PORT="$(grep -E '^GACHA_PORT=' .env 2>/dev/null | head -1 | cut -d= -f2- | tr -d '"'"'"' \r')"
APP_PORT="${APP_PORT:-8765}"
COMFY_PORT="$(grep -E '^GACHA_COMFY_URL=' .env 2>/dev/null | head -1 | sed -E 's#.*:([0-9]+)/?.*#\1#')"
COMFY_PORT="${COMFY_PORT:-8188}"

stop_unit gachaforge-stack
stop_unit "gachaforge-comfyui-${COMFY_PORT}"

# 兜底：单元被 --collect 清掉但进程还残留时，按精确命令行清理。
# 方括号写法避免 pkill 匹配到脚本自身。
if pkill -f '[r]un_server.py' 2>/dev/null; then
  ok "killed leftover backend process"
fi
if pkill -f "[m]ain.py --port ${COMFY_PORT}" 2>/dev/null; then
  ok "killed leftover ComfyUI process on ${COMFY_PORT}"
fi

sleep 1
LEFT=""
for p in "$APP_PORT" "$COMFY_PORT"; do
  if ss -ltn 2>/dev/null | grep -qE ":${p}\b"; then
    LEFT="${LEFT} ${p}"
  fi
done
if [ -n "$LEFT" ]; then
  warn "ports still listening:${LEFT} - check manually (ss -ltnp)"
else
  ok "ports ${APP_PORT}/${COMFY_PORT} free"
fi
