# -*- coding: utf-8 -*-
"""批量产出 See-through 口播角色立绘（直连本地 ComfyUI，不经后端/数据库）。

读取 scripts/talk_chars.json：每位角色的英文外观 tag + 全局 See-through 正/负词，
复用 backend.app.services.comfy.ComfyClient 的 build_workflow/submit/wait_result，
把 1024×1024 立绘落到 data/outputs/talk_chars_<日期>/。

不启动 GachaForge 后端、不碰 gacha.db、不写任何表——纯出图工具。

用法：
  python scripts/gen_talk_chars.py --dry-run          # 只打印 20 条最终 prompt，不连 ComfyUI
  python scripts/gen_talk_chars.py                     # 全部 20 张（已存在的跳过）
  python scripts/gen_talk_chars.py --only 1 5 15       # 只出指定 id
  python scripts/gen_talk_chars.py --force             # 覆盖已有图
  python scripts/gen_talk_chars.py --out DIR --seed-base 200000
  python scripts/gen_talk_chars.py --manifest scripts/news_anchors.json --out DIR
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

MANIFEST = Path(__file__).with_name("talk_chars.json")


def final_prompts(base: dict, ch: dict) -> tuple[str, str]:
    """拼出该角色最终正/负词；男生把基础词里的 1girl 换成 1boy。

    词序按 v2 人设文档：主体与姿态 → 角色外观 tag → 画风/表情后缀 → 背景词。
    背景词必须放最后：Illustrious 的 CLIP 对靠前的词权重更高，背景词提前会
    污染服装配色；末尾也能让灰底在 See-through 分层时干净地被剥掉。
    """
    pos = base["positive"]
    if ch.get("gender") == "boy":
        pos = pos.replace("1girl", "1boy")
    parts = [pos.strip().strip(","), ch["tags"].strip().strip(","),
             base["style"].strip().strip(",")]
    # 兼容早期清单：没有独立 background 字段时不追加（v1 的 base 已含背景词）
    if base.get("background"):
        parts.append(base["background"].strip().strip(","))
    return ", ".join(p for p in parts if p), base["negative"]


def load_manifest(path: Path | None = None) -> dict:
    return json.loads((path or MANIFEST).read_text(encoding="utf-8"))


def build_client(base: dict):
    """直接实例化 ComfyUI 客户端：按清单 checkpoint 覆盖当前预设，其余用默认配置。"""
    from backend.app.services.comfy import ComfyClient

    client = ComfyClient()
    # 用清单指定的 SDXL checkpoint，不依赖库里任何预设；构造一个最小 profile 供 workflow 渲染。
    profile = {
        "checkpoint": base["checkpoint"],
        "loras": [],
        "width": base["width"], "height": base["height"],
        "steps": base["steps"], "cfg": base["cfg"],
        "sampler": base["sampler"], "scheduler": base["scheduler"],
        "workflow": base["workflow"],
    }
    return client, profile


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="批量产出 See-through 口播角色立绘")
    ap.add_argument("--dry-run", action="store_true", help="只打印最终 prompt，不连 ComfyUI")
    ap.add_argument("--only", type=int, nargs="*", help="只出指定 id（空格分隔）")
    ap.add_argument("--force", action="store_true", help="覆盖已存在的图")
    ap.add_argument("--out", type=str, default="", help="输出目录（默认 data/outputs/talk_chars_<日期>）")
    ap.add_argument("--manifest", type=str, default="",
                    help="角色清单 JSON（默认 scripts/talk_chars.json；结构同它即可复用全部出图逻辑）")
    ap.add_argument("--seed-base", type=int, default=None,
                    help="seed 基数（第 i 个角色 = base+i）；不传则优先用清单里每个角色的固定 seed，保证复跑可复现")
    ap.add_argument("--timeout", type=int, default=300, help="单张出图超时秒数")
    args = ap.parse_args(argv)

    manifest_path = Path(args.manifest) if args.manifest else MANIFEST
    data = load_manifest(manifest_path)
    base = data["base"]
    chars = data["characters"]
    if args.only:
        wanted = set(args.only)
        chars = [c for c in chars if c["id"] in wanted]
        missing = wanted - {c["id"] for c in chars}
        if missing:
            print(f"[gen] 未知 id: {sorted(missing)}")
            return 2

    out_dir = Path(args.out) if args.out else ROOT / "data" / "outputs" / f"talk_chars_{datetime.now():%Y%m%d}"
    out_dir = out_dir if out_dir.is_absolute() else ROOT / out_dir

    print(f"[gen] 角色数 {len(chars)}  输出目录 {out_dir}")
    print(f"[gen] workflow={base['workflow']} ckpt={base['checkpoint']} "
          f"{base['width']}x{base['height']} steps={base['steps']} cfg={base['cfg']}")

    if args.dry_run:
        for ch in chars:
            pos, neg = final_prompts(base, ch)
            print(f"\n#{ch['id']:02d} {ch['name']} ({ch['track']})")
            print(f"  POSITIVE: {pos}")
            print(f"  NEGATIVE: {neg}")
        return 0

    from backend.app.services.comfy import ComfyError

    client, profile = build_client(base)
    status = client.status()
    print(f"[gen] ComfyUI {status.get('url')} online={status.get('online')} mock={status.get('mock')}")
    if status.get("mock"):
        print("[gen] 拒绝在 mock 模式产出（会得占位图）。请启动真实 ComfyUI 后重试。")
        return 3
    if not status.get("online"):
        print("[gen] ComfyUI 离线。请先双击 scripts/start.bat 或运行 run_nvidia_gpu.bat。")
        return 3

    out_dir.mkdir(parents=True, exist_ok=True)
    ok, skipped, failed = 0, 0, []
    for idx, ch in enumerate(chars):
        target = out_dir / f"{ch['id']:02d}_{ch['slug']}.png"
        if target.exists() and not args.force:
            print(f"[gen] #{ch['id']:02d} {ch['name']} 跳过（已存在 {target.name}）")
            skipped += 1
            continue
        pos, neg = final_prompts(base, ch)
        # 清单里的固定 seed 优先：已逐张验收过的图复跑必须可复现（#10 曾随机抽到黄脸绿底）
        seed = (args.seed_base + ch["id"]) if args.seed_base is not None \
            else (ch.get("seed") or 200000 + ch["id"])
        print(f"[gen] #{ch['id']:02d} {ch['name']} seed={seed} 提交中…", flush=True)
        try:
            wf = client.build_workflow(profile=profile, prompt=pos, negative=neg, seed=seed,
                                       workflow_name=base["workflow"], prefix=f"talk_{ch['slug']}")
            pid = client.submit(wf)
            t0 = time.monotonic()
            images = client.wait_result(
                pid,
                on_progress=lambda s, t, st: None,
                cancel_check=lambda: False,
                timeout=args.timeout,
            )
            if not images:
                raise ComfyError("未返回图片")
            target.write_bytes(images[0])
            dt = time.monotonic() - t0
            print(f"[gen] #{ch['id']:02d} {ch['name']} 完成 → {target.name} ({dt:.1f}s, {len(images[0])//1024}KB)",
                  flush=True)
            ok += 1
        except Exception as exc:
            print(f"[gen] #{ch['id']:02d} {ch['name']} 失败: {exc}", flush=True)
            failed.append(ch["id"])

    print(f"\n[gen] 汇总 成功={ok} 跳过={skipped} 失败={len(failed)}"
          + (f" 失败id={failed}" if failed else ""))
    print(f"[gen] 输出目录 {out_dir}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
