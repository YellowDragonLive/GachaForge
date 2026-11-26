# -*- coding: utf-8 -*-
"""Plant Milk (Walnut) img2img：拿参考图做底锁构图，重绘成厚涂水彩。

两张参考图是照片感插画，纯 text2img 难以同时锁住俯视构图 + 换风格，
故用 img2img：LoadImage -> ImageScale -> VAEEncode -> KSampler(denoise) -> SaveImage。

用法：
  python scripts/gen_plantmilk_img2img.py --dry-run
  python scripts/gen_plantmilk_img2img.py --only a
  python scripts/gen_plantmilk_img2img.py --only b --denoise 0.6
  python scripts/gen_plantmilk_img2img.py            # 两张都出
"""
from __future__ import annotations

import argparse
import json
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMFY = "http://127.0.0.1:8188"
CKPT = "2025-08\\plantMilkModelSuite_walnut.safetensors"
COMFY_INPUT = Path("X:/ai_tool/ComfyUI_windows_portable_nvidia/ComfyUI_windows_portable/ComfyUI/input")
OUT_DIR = ROOT / "data/outputs/plantmilk_recreate_20261126"

STYLE = ("thick impasto watercolor painting, visible brush strokes, "
         "watercolor paper texture, gouache, painterly illustration, "
         "desaturated muted colors, soft moody light, film grain")
CHAR = ("violet_evergarden, 1girl, solo, blonde hair, blue eyes, long braid, "
        "blue ribbon hair tie, green gemstone brooch")
NEG = ("lowres, worst quality, blurry, jpeg artifacts, watermark, signature, text, "
       "nsfw, nude, extra limbs, bad anatomy, deformed hands, mutation, gross proportions")

SCENES = {
    "a": {
        "label": "A 游泳馆（img2img 锁构图）",
        "image": "ref_a_pool.jpg",
        "pos": ("masterpiece, best quality, " + STYLE + ", high angle wide shot, "
                "abandoned indoor swimming pool, " + CHAR + ", "
                "dark green jacket, black shorts, barefoot, "
                "sitting small in middle left on the pool edge, "
                "long row of white seats with round holes in the foreground, "
                "empty green tiled pool with faded lane lines, steel roof trusses, "
                "white tiered wall in background, hard diagonal sunlight and sharp shadows, "
                "quiet desolate atmosphere, grey green color cast"),
    },
    "b": {
        "label": "B 海边阳台（img2img 锁构图）",
        "image": "ref_b_balcony.jpg",
        "pos": ("masterpiece, best quality, " + STYLE + ", " + CHAR + ", "
                "leaning at open doorway of seaside balcony, looking out at the ocean, "
                "weathered white metal railing with rust spots, folding chair and bamboo plant, "
                "worn tile floor, calm grey sea, overcast soft light, "
                "white dress, melancholic peaceful mood"),
    },
}


def api_get(path: str) -> dict:
    with urllib.request.urlopen(COMFY + path, timeout=15) as r:
        return json.load(r)


def api_post(path: str, payload: dict) -> dict:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(COMFY + path, data=data,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def build_workflow(image: str, prompt: str, seed: int, denoise: float) -> dict:
    return {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": CKPT}},
        "2": {"class_type": "LoadImage", "inputs": {"image": image}},
        "3": {"class_type": "ImageScale", "inputs": {"image": ["2", 0], "upscale_method": "bicubic",
                                                     "width": 768, "height": 1024, "crop": "center"}},
        "4": {"class_type": "VAEEncode", "inputs": {"pixels": ["3", 0], "vae": ["1", 2]}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["1", 1]}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": NEG, "clip": ["1", 1]}},
        "7": {"class_type": "KSampler", "inputs": {
            "seed": seed, "steps": 28, "cfg": 3.0, "sampler_name": "euler",
            "scheduler": "normal", "denoise": denoise,
            "model": ["1", 0], "positive": ["5", 0], "negative": ["6", 0],
            "latent_image": ["4", 0]}},
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["7", 0], "vae": ["1", 2]}},
        "9": {"class_type": "SaveImage", "inputs": {"filename_prefix": "pm_i2i", "images": ["8", 0]}},
    }


def wait_image(pid: str, timeout: int = 300) -> bytes | None:
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        hist = api_get(f"/history/{pid}")
        rec = hist.get(pid)
        if rec and rec.get("outputs"):
            for node in rec["outputs"].values():
                for img in node.get("images", []):
                    name = img["filename"]
                    sub = img.get("subfolder", "")
                    url = (f"/view?filename={urllib.parse.quote(name)}"
                           f"&subfolder={urllib.parse.quote(sub)}&type=output")
                    with urllib.request.urlopen(COMFY + url, timeout=30) as r:
                        return r.read()
        time.sleep(1.5)
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only", nargs="*", choices=list(SCENES))
    ap.add_argument("--seed", type=int, default=320000)
    ap.add_argument("--denoise", type=float, default=0.55)
    ap.add_argument("--timeout", type=int, default=300)
    args = ap.parse_args()

    keys = args.only or list(SCENES)
    for i, k in enumerate(keys):
        sc = SCENES[k]
        seed = args.seed + i * 101
        print(f"\n[{k}] {sc['label']}  seed={seed}  denoise={args.denoise}")
        if args.dry_run:
            print("  POS:", sc["pos"])
            continue
        wf = build_workflow(sc["image"], sc["pos"], seed, args.denoise)
        pid = api_post("/prompt", {"prompt": wf, "client_id": "plantmilk-i2i"})["prompt_id"]
        t0 = time.monotonic()
        data = wait_image(pid, args.timeout)
        if not data:
            print(f"  [FAIL] 超时无图 pid={pid}")
            continue
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        target = OUT_DIR / f"{k}_i2i.png"
        target.write_bytes(data)
        print(f"  [OK] -> {target.name} ({time.monotonic()-t0:.1f}s, {len(data)//1024}KB)")
    print(f"\n输出目录 {OUT_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
