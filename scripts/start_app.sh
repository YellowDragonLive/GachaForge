#!/usr/bin/env bash
# GachaForge 仅前后端（Linux）—— 对齐 scripts/start_app.bat：
#   完全不探测、不启动、不等待 ComfyUI。UI 正常工作，出图需要 ComfyUI
#   已经在 GACHA_COMFY_URL 上跑着（自己开，或用 scripts/start.sh）。
#
# 用法：bash scripts/start_app.sh
set -uo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || exit 1

TAG="app"
hr()  { printf '%s\n' "============================================================"; }
ok()  { echo "[$TAG] $*"; }
warn(){ echo "[$TAG][WARN] $*"; }
fail(){ echo "[$TAG][FAIL] $*"; exit 1; }

hr
echo "  GachaForge / app only (ComfyUI is NOT managed here)"
hr

if [ ! -f ".env" ]; then
  cp .env.example .env || fail "无法从 .env.example 创建 .env"
  ok ".env created from .env.example"
fi

# 与 start.sh / start_app.bat 相同的解释器探测；GACHA_PYTHON 是逃生口。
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
  if [ "${GACHA_NO_BOOTSTRAP:-0}" = "1" ]; then
    fail "没有带核心依赖的 Python（GACHA_PYTHON / .venv / runtime/python / PATH 都试过）"
  fi
  BASE="$(command -v python3 || true)"
  [ -n "$BASE" ] || fail "系统里找不到 python3，无法创建 .venv"
  ok "首次运行：在项目内创建 .venv 并安装依赖（仅此一次）"
  "$BASE" -m venv .venv || fail "创建 .venv 失败"
  .venv/bin/python -m pip install --disable-pip-version-check -r requirements.txt \
    || fail "依赖安装失败；可手动执行 .venv/bin/pip install -r requirements.txt"
  PY="$ROOT/.venv/bin/python"
fi
ok "Python: ${PY#$ROOT/}"

export PYTHONPATH=""
if [ -d "$ROOT/vendor/pydeps/onnxruntime/capi" ] \
   && ls "$ROOT/vendor/pydeps/onnxruntime/capi"/*.so >/dev/null 2>&1; then
  export PYTHONPATH="$ROOT/vendor/pydeps"
  ok "ONNX deps: vendor/pydeps (native .so)"
else
  warn "vendor/pydeps 是 Windows 版，Linux 跳过；语义面板可能降级"
fi

# 不链接 UNet 权重、不探测 ComfyUI、不自启 ComfyUI。
"$PY" scripts/init_db.py || fail "init_db 失败"
"$PY" scripts/migrate_legacy.py --if-empty || fail "migrate_legacy 失败"

"$PY" scripts/probe_server.py --kill || fail "端口清理失败"

ok "Starting app - browser opens automatically..."
exec "$PY" scripts/run_server.py
