#!/usr/bin/env bash
# GachaForge 全栈启动（Linux）—— 对齐 scripts/start.bat 的行为：
#   .env → 找 Python → 挂载本地 ONNX 依赖 → ComfyUI 探测/自启/等待 →
#   链接 UNet 权重 → 建库/迁移/语义索引 → 清理旧端口 → 前台跑后端。
#
# 用法：
#   bash scripts/start.sh              # 全栈（ComfyUI 不在就拉起）
#   GACHA_COMFY_AUTO=0 bash scripts/start.sh   # 不碰 ComfyUI，离线用 mock 图
#   GACHA_PYTHON=/path/to/python bash scripts/start.sh  # 指定后端解释器
#
# 与 Windows 版的关键差异（Linux 侧现状）：
#   * 项目里的 runtime/python 是 Windows 解释器，Linux 不能用；默认用 .venv。
#   * ComfyUI 是 ~/ComfyUI + miniforge 的 comfyui 环境（见 ~/run_moss.sh），
#     不是 X 盘的 portable 版；端口取 .env 的 GACHA_COMFY_URL（默认 8188）。
#   * vendor/pydeps 里的 onnxruntime 是 Windows .pyd，Linux 直接跳过挂载，
#     语义面板会优雅降级，不影响出图。
set -uo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || exit 1

TAG="start"
hr()  { printf '%s\n' "============================================================"; }
ok()  { echo "[$TAG] $*"; }
warn(){ echo "[$TAG][WARN] $*"; }
fail(){ echo "[$TAG][FAIL] $*"; exit 1; }

hr
echo "  GachaForge / ComfyUI local gacha tool (Linux)"
hr

# ---------------------------------------------------------------- .env ----
if [ ! -f ".env" ]; then
  cp .env.example .env || fail "无法从 .env.example 创建 .env"
  ok ".env created from .env.example"
fi

# ------------------------------------------------------------- Python -----
# 探测顺序与 start.bat 一致；GACHA_PYTHON 是逃生口。Linux 上 runtime/python
# 是 Windows 版，会直接被依赖检查淘汰，不必特意删除。
CORECHECK='import fastapi,uvicorn,sqlalchemy,alembic,httpx,websockets,PIL'
PY=""
for cand in "${GACHA_PYTHON:-}" "$ROOT/.venv/bin/python" "$ROOT/runtime/python/bin/python" "$(command -v python3 || true)"; do
  [ -n "$cand" ] || continue
  [ -x "$cand" ] || continue
  if "$cand" -c "$CORECHECK" >/dev/null 2>&1; then
    PY="$cand"
    break
  fi
done

if [ -z "$PY" ]; then
  # 首次运行兜底：在项目内建一次 venv。已装依赖时永远不会走到这里。
  if [ "${GACHA_NO_BOOTSTRAP:-0}" = "1" ]; then
    fail "没有带核心依赖的 Python（GACHA_PYTHON / .venv / runtime/python / PATH 都试过）"
  fi
  BASE="$(command -v python3 || true)"
  [ -n "$BASE" ] || fail "系统里找不到 python3，无法创建 .venv"
  ok "首次运行：在项目内创建 .venv 并安装依赖（仅此一次，不改动系统环境）"
  "$BASE" -m venv .venv || fail "创建 .venv 失败"
  .venv/bin/python -m pip install --disable-pip-version-check -r requirements.txt \
    || fail "依赖安装失败；可手动执行 .venv/bin/pip install -r requirements.txt"
  PY="$ROOT/.venv/bin/python"
fi
ok "Python: ${PY#$ROOT/}"

# WorkBuddy 终端会往 PYTHONPATH 塞 shim；和 bat 一样覆盖而不是追加。
# 但 vendor/pydeps 当前是 Windows .pyd，Linux 下挂上去只会 import 失败，
# 所以只有确认是 Linux .so 才挂载，否则让语义面板走优雅降级。
export PYTHONPATH=""
if [ -d "$ROOT/vendor/pydeps/onnxruntime/capi" ] \
   && ls "$ROOT/vendor/pydeps/onnxruntime/capi"/*.so >/dev/null 2>&1; then
  export PYTHONPATH="$ROOT/vendor/pydeps"
  ok "ONNX deps: vendor/pydeps (native .so)"
else
  warn "vendor/pydeps 是 Windows 版，Linux 跳过；语义面板可能降级"
fi

# -------------------------------------------------------------- ComfyUI ---
# 端口来自 .env，绝不硬编码第二个值：否则 .env 改成 8189 后会白等 8188。
COMFY_URL="$("$PY" - <<'PYEOF'
import os
try:
    from backend.app.config import get_settings
    print(get_settings().comfy_url.rstrip("/"))
except Exception:
    print(os.environ.get("GACHA_COMFY_URL", "http://127.0.0.1:8188").rstrip("/"))
PYEOF
)"
COMFY_URL="${COMFY_URL:-http://127.0.0.1:8188}"
COMFY_PORT="$("$PY" -c 'import sys; from urllib.parse import urlparse; print(urlparse(sys.argv[1]).port or 8188)' "$COMFY_URL")"
COMFY_HOST="$("$PY" -c 'import sys; from urllib.parse import urlparse; print(urlparse(sys.argv[1]).hostname or "127.0.0.1")' "$COMFY_URL")"
COMFY_DIR="${GACHA_COMFY_DIR:-$HOME/ComfyUI}"
COMFY_PY="${GACHA_COMFY_PYTHON:-$HOME/miniforge3/envs/comfyui/bin/python}"

comfy_up() {
  "$PY" scripts/probe_comfy.py >/dev/null 2>&1
}

if comfy_up; then
  ok "ComfyUI online at $COMFY_URL - real generation mode"
else
  if [ "${GACHA_COMFY_AUTO:-1}" = "0" ]; then
    warn "GACHA_COMFY_AUTO=0 - 跳过 ComfyUI 自启，使用 mock 模式"
    export GACHA_COMFY_MOCK=1
  else
    # Linux ComfyUI：~/ComfyUI + miniforge comfyui 环境（对齐 ~/run_moss.sh）
    COMFY_LOG="${GACHA_COMFY_LOG:-$COMFY_DIR/_gachaforge_${COMFY_PORT}.log}"
    UNIT="gachaforge-comfyui-${COMFY_PORT}"

    if [ ! -f "$COMFY_DIR/main.py" ]; then
      warn "找不到 $COMFY_DIR/main.py；ComfyUI 未自启，使用 mock 模式"
      warn "可设置 GACHA_COMFY_DIR 指向 ComfyUI 根目录"
      export GACHA_COMFY_MOCK=1
    elif [ ! -x "$COMFY_PY" ]; then
      warn "找不到 ComfyUI 解释器 $COMFY_PY；使用 mock 模式"
      warn "可设置 GACHA_COMFY_PYTHON，或先跑 ~/setup_comfyui_linux.sh"
      export GACHA_COMFY_MOCK=1
    else
      ok "ComfyUI offline - launching $COMFY_DIR on $COMFY_HOST:$COMFY_PORT"
      ok "独立后台实例会常驻；日志：$COMFY_LOG"
      : > "$COMFY_LOG"
      systemctl --user reset-failed "$UNIT" >/dev/null 2>&1 || true

      # systemd-run 必须用 service 模式（不能 --scope）：scope 会继承沙盒的
      # 4 GiB RLIMIT_AS，13GB 权重加载必炸。--collect 避免失败单元堆积。
      STARTED=0
      if command -v systemd-run >/dev/null 2>&1 \
         && systemctl --user show-environment >/dev/null 2>&1; then
        if timeout 10 systemd-run --user --unit="$UNIT" --collect \
             --expand-environment=no \
             --property=WorkingDirectory="$COMFY_DIR" \
             --property=StandardOutput=file:"$COMFY_LOG" \
             --property=StandardError=append:"$COMFY_LOG" \
             "$COMFY_PY" -s main.py --port "$COMFY_PORT" --disable-auto-launch \
             >/dev/null 2>&1; then
          STARTED=1
          ok "常驻方式：systemd 用户服务 $UNIT"
        fi
      fi
      if [ "$STARTED" -eq 0 ]; then
        nohup setsid "$COMFY_PY" -s main.py --port "$COMFY_PORT" --disable-auto-launch \
          >>"$COMFY_LOG" 2>&1 </dev/null &
        ok "常驻方式：nohup setsid（pid $!）"
      fi

      TRIES="${GACHA_COMFY_TRIES:-180}"
      i=0
      while [ "$i" -lt "$TRIES" ]; do
        comfy_up && break
        i=$((i + 1))
        if [ $((i % 15)) -eq 0 ]; then
          ok "waiting for ComfyUI at $COMFY_URL - $i/$TRIES"
        fi
        sleep 1
      done

      if comfy_up; then
        ok "ComfyUI online - real generation mode"
      else
        warn "ComfyUI 未能就绪（日志尾部）："
        tail -25 "$COMFY_LOG" 2>/dev/null | sed 's/^/    /' || true
        warn "Continuing in MOCK mode - placeholder images."
        export GACHA_COMFY_MOCK=1
      fi
    fi
  fi
fi

# ------------------------------------------------------- UNet 权重桥接 ----
# 必须在 ComfyUI 启动前做；ComfyUI 启动时扫描模型目录。
# Linux 布局是 $COMFY_DIR/models；Windows portable 是 $COMFY_DIR/ComfyUI/models。
MODELS_DIR=""
for d in "${GACHA_COMFY_MODELS:-}" "$COMFY_DIR/models" "$COMFY_DIR/ComfyUI/models"; do
  [ -n "$d" ] || continue
  [ -d "$d" ] || continue
  MODELS_DIR="$d"
  break
done
if [ -n "$MODELS_DIR" ]; then
  "$PY" scripts/link_unet_models.py --models-dir "$MODELS_DIR" --quiet || true
fi

# ------------------------------------------------------------ DB / 索引 ----
"$PY" scripts/init_db.py || fail "init_db 失败"
"$PY" scripts/migrate_legacy.py --if-empty || fail "migrate_legacy 失败"
"$PY" scripts/build_semantics.py --if-missing || warn "语义索引构建失败，已跳过（不阻塞启动）"

# --------------------------------------------------------- 端口 / 服务 -----
# --kill 只处理自己的 run_server.py/uvicorn 进程，不会碰 ComfyUI。
"$PY" scripts/probe_server.py --kill || fail "端口清理失败"

ok "Starting server - browser opens automatically..."
exec "$PY" scripts/run_server.py
