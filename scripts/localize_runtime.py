# -*- coding: utf-8 -*-
"""把当前可用的 Python 运行环境整体搬进项目 runtime/python，脱离 WorkBuddy。

背景：双击 start.bat 时系统 PATH 的 python 是 miniconda（只有 httpx），核心依赖
过去装在 WorkBuddy 自带 Python 里。那意味着项目换机器 / 关掉 WorkBuddy 就不能跑。
本脚本把整套 CPython（解释器 + stdlib + site-packages）复制到 X:\\image\\runtime\\python，
之后 start.bat / clean.bat 一律优先用项目内解释器，不再找 WorkBuddy。

全程离线复制，不 pip、不下载。用法：
    python scripts/localize_runtime.py                 # 复制/补齐
    python scripts/localize_runtime.py --check         # 只校验项目内解释器
    python scripts/localize_runtime.py --force         # 目标已存在也强制重搬
    set GACHA_RUNTIME_SOURCE=...\\python.exe             # 显式指定源解释器
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "runtime" / "python"
CORECHECK = "import fastapi,uvicorn,sqlalchemy,alembic,httpx,websockets,PIL"
EXTRA_CHECK = "import onnxruntime,tokenizers"
IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo")


def _exe_ok(exe: Path) -> bool:
    if not exe.is_file():
        return False
    try:
        r = subprocess.run([str(exe), "-c", CORECHECK],
                           capture_output=True, timeout=30)
        return r.returncode == 0
    except Exception:
        return False


def _source_candidates() -> list[Path]:
    out: list[Path] = []
    raw = os.environ.get("GACHA_RUNTIME_SOURCE", "").strip()
    if raw:
        out.append(Path(raw))
    # 当前解释器本身（从 WorkBuddy Python 跑本脚本时就是它）
    if sys.prefix:
        out.append(Path(sys.prefix) / "python.exe")
    # 最后兜底：本机 WorkBuddy 的已装依赖版本；仅用于本次迁移，之后不再依赖
    base = Path.home() / ".workbuddy" / "binaries" / "python" / "versions"
    if base.is_dir():
        for d in sorted(base.iterdir(), reverse=True):
            exe = d / "python.exe"
            if exe.is_file():
                out.append(exe)
    seen: set[str] = set()
    uniq = []
    for p in out:
        key = str(p.resolve()).lower()
        if key not in seen:
            seen.add(key)
            uniq.append(p)
    return uniq


def check_target(exe: Path) -> tuple[bool, str]:
    if not _exe_ok(exe):
        return False, "核心依赖校验失败：" + str(exe)
    r = subprocess.run([str(exe), "-c", EXTRA_CHECK], capture_output=True)
    extra = "OK" if r.returncode == 0 else "缺失（语义面板会降级）"
    return True, f"核心依赖 OK / ONNX 依赖 {extra} · {exe}"


def localize(source: Path, force: bool) -> dict:
    src_root = source.parent if source.name.lower() == "python.exe" else source
    src_root = src_root.resolve()
    exe = src_root / "python.exe"
    if not _exe_ok(exe):
        return {"ok": False, "reason": f"源解释器没有核心依赖：{exe}"}
    if src_root == TARGET.resolve():
        return {"ok": True, "skipped": True, "target": str(TARGET),
                "reason": "已经是项目内运行环境"}

    TARGET.parent.mkdir(parents=True, exist_ok=True)
    if TARGET.exists() and force:
        shutil.rmtree(TARGET)
    # dirs_exist_ok 让重复执行变成「补齐」而不是「整目录删了重来」
    shutil.copytree(src_root, TARGET, ignore=IGNORE, dirs_exist_ok=True)
    ok, detail = check_target(TARGET / "python.exe")
    return {"ok": ok, "skipped": False, "source": str(src_root),
            "target": str(TARGET), "detail": detail,
            "reason": "" if ok else "复制后校验失败"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只校验项目内运行环境")
    ap.add_argument("--force", action="store_true", help="目标存在时强制重搬")
    args = ap.parse_args()

    if args.check:
        ok, detail = check_target(TARGET / "python.exe")
        print(("[runtime] " + detail) if ok else ("[runtime] FAIL " + detail))
        return 0 if ok else 1

    if TARGET.exists() and not args.force:
        ok, detail = check_target(TARGET / "python.exe")
        if ok:
            print("[runtime] 已就绪，跳过：" + detail)
            return 0
        print("[runtime] 目标存在但不可用，补齐/重搬：" + detail)

    for src in _source_candidates():
        r = localize(src, args.force)
        if r["ok"]:
            if r.get("skipped"):
                print("[runtime] " + r["reason"])
            else:
                print("[runtime] 从本机搬入（零下载）：" + r["source"])
                print("[runtime] -> " + r["target"])
                print("[runtime] " + r["detail"])
            return 0
        print("[runtime] 跳过不可用候选：" + r["reason"], file=sys.stderr)

    print("[runtime] FAIL：没找到带核心依赖的 Python。可用 "
          "GACHA_RUNTIME_SOURCE 指定源解释器。", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
