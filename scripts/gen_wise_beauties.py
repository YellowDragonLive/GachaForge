#!/usr/bin/env python3
"""用 seethrough_ready_api.json workflow 生成「黑发智慧型美女 × 5 画师」。

人设在 scripts/wise_beauties_seethrough.json。注入点：
  节点 2 = 主正向（TextBoxMira）  -> composition + style + bg + artist_style + tags
  节点 3 = 主负向（TextBoxMira）  -> base.negative
  节点 4 = FaceDetailer 正向      -> base.face_detail
  节点 10/16/19 = 三个 KSampler   -> seed 统一改成角色 seed
  节点 20 = SaveImage prefix      -> 角色 slug，便于识别

用法：
  python scripts/gen_wise_beauties.py --dry-run          # 只打印注入后的 prompt
  python scripts/gen_wise_beauties.py --only 1           # 先出 1 张验证
  python scripts/gen_wise_beauties.py                    # 全量 5 张
"""
from __future__ import annotations

import argparse
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COMFY = "http://127.0.0.1:8188"


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def final_prompt(base: dict, ch: dict) -> str:
    """画师 tag 置顶 -> 构图 -> 风格 -> 背景 -> 角色特征（顺序固定，逐字可复现）。"""
    parts = [
        ch["artist_style"],
        base["composition"],
        base["style"],
        base["background"],
        ch["tags"],
    ]
    return ", ".join(p.strip().strip(",") for p in parts if p and p.strip())


def build_workflow(tpl: dict, base: dict, ch: dict) -> dict:
    wf = json.loads(json.dumps(tpl))  # deep copy
    pos = final_prompt(base, ch)
    wf["2"]["inputs"]["text"] = pos
    wf["3"]["inputs"]["text"] = base["negative"]
    wf["4"]["inputs"]["text"] = base["face_detail"]
    seed = ch["seed"]
    for node in ("10", "16", "19"):
        if node in wf and "seed" in wf[node]["inputs"]:
            wf[node]["inputs"]["seed"] = seed
    wf["20"]["inputs"]["filename_prefix"] = f"wise_{ch['slug']}"
    return wf


def queue_prompt(wf: dict) -> str:
    data = json.dumps({"prompt": wf}).encode("utf-8")
    req = urllib.request.Request(f"{COMFY}/prompt", data=data,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        result = json.loads(resp.read())
    if "error" in result:
        raise RuntimeError(f"ComfyUI 拒绝任务: {result['error']}")
    return result["prompt_id"]


def wait_result(prompt_id: str, timeout: int = 600):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"{COMFY}/history/{prompt_id}", timeout=15) as resp:
                history = json.loads(resp.read())
        except urllib.error.HTTPError:
            history = {}
        if prompt_id in history:
            entry = history[prompt_id]
            if entry.get("status", {}).get("status_str") == "error":
                msgs = entry.get("status", {}).get("messages", [])
                raise RuntimeError(f"ComfyUI 执行出错: {msgs[-1] if msgs else 'unknown'}")
            outs = []
            for node in entry.get("outputs", {}).values():
                outs.extend(node.get("images", []))
            return outs
        time.sleep(1)
    raise TimeoutError(f"等待出图超时 ({timeout}s)")


def download_image(info: dict) -> bytes:
    q = (f"filename={urllib.parse.quote(info['filename'])}"
         f"&subfolder={urllib.parse.quote(info.get('subfolder', ''))}"
         f"&type={info.get('type', 'output')}")
    with urllib.request.urlopen(f"{COMFY}/view?{q}", timeout=60) as resp:
        return resp.read()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="黑发智慧型美女 × 5 画师（seethrough workflow）")
    ap.add_argument("--manifest", default="scripts/wise_beauties_seethrough.json")
    ap.add_argument("--out", default="", help="输出目录（默认 data/outputs/wise_beauties_<日期>）")
    ap.add_argument("--only", type=int, nargs="*", help="只出指定 id")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--dry-run", action="store_true", help="只打印注入后的 prompt")
    args = ap.parse_args(argv)

    mpath = Path(args.manifest) if Path(args.manifest).is_absolute() else ROOT / args.manifest
    data = load_json(mpath)
    base = data["base"]
    tpl_path = Path(data["workflow"])
    if not tpl_path.is_absolute():
        tpl_path = (ROOT / tpl_path).resolve()
    tpl = load_json(tpl_path)
    chars = data["characters"]
    if args.only:
        wanted = set(args.only)
        chars = [c for c in chars if c["id"] in wanted]

    out = Path(args.out) if args.out else ROOT / "data" / "outputs" / f"wise_beauties_{datetime.now():%Y%m%d}"
    out = out if out.is_absolute() else ROOT / out

    print(f"[wb] 角色数 {len(chars)}  workflow={tpl_path.name}")
    print(f"[wb] ckpt={tpl['1']['inputs']['ckpt_name']}  out={out}")

    if args.dry_run:
        for ch in chars:
            wf = build_workflow(tpl, base, ch)
            print(f"\n#{ch['id']:02d} {ch['name']}  seed={ch['seed']}")
            print(f"  正向: {wf['2']['inputs']['text']}")
            print(f"  负向: {wf['3']['inputs']['text'][:120]}...")
        return 0

    try:
        with urllib.request.urlopen(f"{COMFY}/system_stats", timeout=5) as resp:
            json.loads(resp.read())
    except Exception as exc:
        print(f"[wb] ComfyUI 离线: {exc}")
        return 3

    out.mkdir(parents=True, exist_ok=True)
    ok, skipped, failed = 0, 0, []
    for ch in chars:
        target = out / f"{ch['id']:02d}_{ch['slug']}.png"
        if target.exists() and not args.force:
            print(f"[wb] #{ch['id']:02d} 跳过（已存在）", flush=True)
            skipped += 1
            continue
        wf = build_workflow(tpl, base, ch)
        print(f"[wb] #{ch['id']:02d} {ch['name']} seed={ch['seed']} 提交中…", flush=True)
        try:
            pid = queue_prompt(wf)
            t0 = time.monotonic()
            images = wait_result(pid, args.timeout)
            if not images:
                raise RuntimeError("未返回图片")
            target.write_bytes(download_image(images[0]))
            dt = time.monotonic() - t0
            print(f"[wb] #{ch['id']:02d} 完成 → {target.name} ({dt:.1f}s, "
                  f"{target.stat().st_size // 1024}KB)", flush=True)
            ok += 1
        except Exception as exc:
            print(f"[wb] #{ch['id']:02d} 失败: {exc}", flush=True)
            failed.append(ch["id"])

    print(f"\n[wb] 汇总 成功={ok} 跳过={skipped} 失败={len(failed)}"
          + (f" 失败id={failed}" if failed else ""))
    print(f"[wb] 输出目录 {out}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
