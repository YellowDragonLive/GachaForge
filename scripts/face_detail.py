#!/usr/bin/env python3
"""对已有的口播/主播立绘做局部脸部 detail（FaceDetailer）。

关键约束：重绘脸部时，**正向/负向词必须和原图逐字一致**——直接从出图清单
用 gen_talk_chars.final_prompts() 取，checkpoint 也沿用清单里的那个。这样脸部
细节被增强的同时，画师风格/服装/构图不会因为换了提示词而漂移。

工作流写法参考 C:/Users/13410/.codex/skills/sdxl-text2img 的 fix_workflow.json
（LoadImage → Checkpoint → CLIPTextEncode ×2 → UltralyticsDetectorProvider →
FaceDetailer → SaveImage），但去掉 skill 默认的 ", detailed face, beautiful eyes,
intricate iris" 拼接——用户要求"输入一样的 prompt 再 detail face"。

用法：
  python scripts/face_detail.py --dry-run
  python scripts/face_detail.py --only 1                       # 先出 1 张验证
  python scripts/face_detail.py --denoise 0.45                 # 全量
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COMFY = "http://127.0.0.1:8188"

# 与出图脚本完全相同的 prompt 拼接，保证 detail 用的是原图那条词
import sys
sys.path.insert(0, str(ROOT))
from scripts.gen_talk_chars import final_prompts, load_manifest  # noqa: E402


def upload_image(path: Path) -> str:
    """上传图片到 ComfyUI input 目录，返回上传后的文件名。"""
    boundary = "----GachaForgeFaceDetailBoundary"
    body = (
        f'--{boundary}\r\n'
        f'Content-Disposition: form-data; name="image"; filename="{path.name}"\r\n'
        f'Content-Type: {mimetypes.guess_type(path.name)[0] or "image/png"}\r\n\r\n'
    ).encode("utf-8") + path.read_bytes() + f'\r\n--{boundary}--\r\n'.encode("utf-8")
    req = urllib.request.Request(
        f"{COMFY}/upload/image", data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read()).get("name", path.name)


def build_facedetail_wf(
    image_name: str, checkpoint: str, positive: str, negative: str,
    seed: int, steps: int, cfg: float, sampler: str, scheduler: str,
    denoise: float, prefix: str,
) -> dict:
    """构造 FaceDetailer API 工作流：prompt 原样注入，不做任何拼接。"""
    return {
        "1": {"class_type": "LoadImage", "inputs": {"image": image_name, "upload": "image"}},
        "2": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": checkpoint}},
        "3": {"class_type": "CLIPTextEncode", "inputs": {"text": positive, "clip": ["2", 1]}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"text": negative, "clip": ["2", 1]}},
        "5": {"class_type": "UltralyticsDetectorProvider",
              "inputs": {"model_name": "bbox/face_yolov8m.pt"}},
        "6": {
            "class_type": "FaceDetailer",
            "inputs": {
                "image": ["1", 0], "model": ["2", 0], "clip": ["2", 1], "vae": ["2", 2],
                "positive": ["3", 0], "negative": ["4", 0], "bbox_detector": ["5", 0],
                "seed": seed, "steps": steps, "cfg": cfg,
                "sampler_name": sampler, "scheduler": scheduler,
                "denoise": denoise,
                "guide_size": 512, "guide_size_for": True, "max_size": 1024,
                "feather": 5, "noise_mask": True, "force_inpaint": True,
                "bbox_threshold": 0.5, "bbox_dilation": 10, "bbox_crop_factor": 3.0,
                "sam_detection_hint": "center-1", "sam_dilation": 0, "sam_threshold": 0.93,
                "sam_bbox_expansion": 0, "sam_mask_hint_threshold": 0.7,
                "sam_mask_hint_use_negative": "False", "drop_size": 10,
                "wildcard": "", "cycle": 1,
            },
        },
        "7": {"class_type": "SaveImage", "inputs": {"images": ["6", 0], "filename_prefix": prefix}},
    }


def queue_prompt(wf: dict) -> str:
    data = json.dumps({"prompt": wf}).encode("utf-8")
    req = urllib.request.Request(f"{COMFY}/prompt", data=data,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        result = json.loads(resp.read())
    if "error" in result:
        raise RuntimeError(f"ComfyUI 拒绝任务: {result['error']}")
    return result["prompt_id"]


def wait_result(prompt_id: str, timeout: int = 300):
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
    raise TimeoutError(f"等待 face detail 超时 ({timeout}s)")


def download_image(info: dict) -> bytes:
    q = (f"filename={urllib.parse.quote(info['filename'])}"
         f"&subfolder={urllib.parse.quote(info.get('subfolder', ''))}"
         f"&type={info.get('type', 'output')}")
    with urllib.request.urlopen(f"{COMFY}/view?{q}", timeout=30) as resp:
        return resp.read()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="对已有立绘做 FaceDetailer 脸部 detail（prompt 与原图一致）")
    ap.add_argument("--manifest", default="scripts/news_anchors_artists.json")
    ap.add_argument("--src", default="data/outputs/news_artists_20261122", help="原图目录")
    ap.add_argument("--out", default="", help="输出目录（默认 data/outputs/news_artists_facedetail_<日期>）")
    ap.add_argument("--only", type=int, nargs="*", help="只处理指定 id")
    ap.add_argument("--force", action="store_true", help="覆盖已存在的输出")
    ap.add_argument("--denoise", type=float, default=0.4, help="脸部重绘强度（默认 0.4）")
    ap.add_argument("--timeout", type=int, default=300)
    ap.add_argument("--dry-run", action="store_true", help="只打印将要用的 prompt，不连 ComfyUI")
    args = ap.parse_args(argv)

    data = load_manifest(Path(args.manifest) if Path(args.manifest).is_absolute()
                         else ROOT / args.manifest)
    base = data["base"]
    chars = data["characters"]
    if args.only:
        wanted = set(args.only)
        chars = [c for c in chars if c["id"] in wanted]

    src = Path(args.src) if Path(args.src).is_absolute() else ROOT / args.src
    out = Path(args.out) if args.out else ROOT / "data" / "outputs" / f"news_artists_facedetail_{datetime.now():%Y%m%d}"
    out = out if out.is_absolute() else ROOT / out

    print(f"[fd] 角色数 {len(chars)}  src={src}  out={out}")
    print(f"[fd] ckpt={base['checkpoint']} steps={base['steps']} cfg={base['cfg']} "
          f"sampler={base['sampler']} denoise={args.denoise}")

    if args.dry_run:
        for ch in chars:
            pos, neg = final_prompts(base, ch)
            print(f"\n#{ch['id']:02d} {ch['name']}")
            print(f"  POSITIVE: {pos}")
            print(f"  NEGATIVE: {neg}")
        return 0

    try:
        with urllib.request.urlopen(f"{COMFY}/system_stats", timeout=5) as resp:
            json.loads(resp.read())
    except Exception as exc:
        print(f"[fd] ComfyUI 离线，无法 face detail: {exc}")
        return 3

    out.mkdir(parents=True, exist_ok=True)
    ok, skipped, failed = 0, 0, []
    for ch in chars:
        src_img = src / f"{ch['id']:02d}_{ch['slug']}.png"
        target = out / f"{ch['id']:02d}_{ch['slug']}.png"
        if not src_img.is_file():
            print(f"[fd] #{ch['id']:02d} 原图不存在: {src_img}")
            failed.append(ch["id"])
            continue
        if target.exists() and not args.force:
            print(f"[fd] #{ch['id']:02d} 跳过（已存在 {target.name}）")
            skipped += 1
            continue

        pos, neg = final_prompts(base, ch)  # 与原图逐字一致
        seed = ch.get("seed") or 200000 + ch["id"]
        print(f"[fd] #{ch['id']:02d} {ch['name']} seed={seed} 上传+提交中…", flush=True)
        try:
            uploaded = upload_image(src_img)
            wf = build_facedetail_wf(
                image_name=uploaded, checkpoint=base["checkpoint"],
                positive=pos, negative=neg, seed=seed,
                steps=base["steps"], cfg=base["cfg"],
                sampler=base["sampler"], scheduler=base["scheduler"],
                denoise=args.denoise, prefix=f"fd_{ch['slug']}",
            )
            pid = queue_prompt(wf)
            t0 = time.monotonic()
            images = wait_result(pid, args.timeout)
            if not images:
                raise RuntimeError("未返回图片")
            target.write_bytes(download_image(images[0]))
            dt = time.monotonic() - t0
            print(f"[fd] #{ch['id']:02d} 完成 → {target.name} ({dt:.1f}s, "
                  f"{target.stat().st_size//1024}KB)", flush=True)
            ok += 1
        except Exception as exc:
            print(f"[fd] #{ch['id']:02d} 失败: {exc}", flush=True)
            failed.append(ch["id"])

    print(f"\n[fd] 汇总 成功={ok} 跳过={skipped} 失败={len(failed)}"
          + (f" 失败id={failed}" if failed else ""))
    print(f"[fd] 输出目录 {out}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
