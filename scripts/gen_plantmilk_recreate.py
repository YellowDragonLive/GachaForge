# -*- coding: utf-8 -*-
"""用 Plant Milk (Walnut / ymk3.0.0) 复刻两张参考图，并出一版 B 场景 Violet 变体。

直连本地 ComfyUI，原生 HTTP + sdxl_minimal.json（纯内置节点），不走后端/数据库。
模型官方推荐：Euler / cfg 3 / 28 steps（Walnut）。

用法：
  python scripts/gen_plantmilk_recreate.py --dry-run       # 打印 prompt 不连服务
  python scripts/gen_plantmilk_recreate.py --only a        # 只出 A（泳池）
  python scripts/gen_plantmilk_recreate.py --only b        # 只出 B（阳台）
  python scripts/gen_plantmilk_recreate.py --only bv       # 只出 B 的 violet 变体
  python scripts/gen_plantmilk_recreate.py                 # 全部
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMFY = "http://127.0.0.1:8188"
CKPT = "2025-08\\plantMilkModelSuite_walnut.safetensors"
WF_TEMPLATE = ROOT / "backend/workflows/sdxl_minimal.json"
OUT_DIR = ROOT / "data/outputs/plantmilk_recreate_20261126"

# 两张参考图的共同主体（金发编发 + 蓝发带 + 复古/废弃场景 + 厚涂水彩冷调）
# violet = 薇尔莉特·伊芙加登（《紫罗兰永恒花园》），参考图主角就是她
# 风格词前置并重复：CLIP 对靠前 token 权重更高；角色 tag 靠后避免压过构图
STYLE = ("thick impasto watercolor painting, visible brush strokes, "
         "watercolor paper texture, gouache, painterly illustration, "
         "desaturated muted colors, soft moody light")
CHAR = ("violet_evergarden, 1girl, solo, blonde hair, blue eyes, "
        "long braid, blue ribbon hair tie, green gemstone brooch")
BASE = ("masterpiece, best quality, very aesthetic, highres, " + STYLE)
NEG = ("lowres, worst quality, bad quality, blurry, jpeg artifacts, watermark, "
       "signature, text, nsfw, nude, extra limbs, bad anatomy, deformed hands, "
       "mutation, gross proportions, out of frame")

SCENES = {
    "a": {
        "label": "A 游泳馆看台（Violet）",
        # 构图词前置：俯瞰、广角、人物在左上且很小；白色明确为成排看台座椅
        "pos": ("masterpiece, best quality, highres, " + STYLE + ", "
                "extreme wide shot from above, high angle looking down, "
                "tiny figure small in upper left corner, "
                " vast indoor swimming pool hall, "
                "long rows of white stadium seats, white spectator bleachers, "
                "empty white seats arranged in neat rows filling the foreground, "
                "green tiled swimming pool with faded lane lines to the right, "
                "steel roof trusses, tall windows, hard diagonal sunlight, "
                + CHAR + ", dark green jacket, black shorts, barefoot, "
                "sitting alone on the edge of the pool, "
                "quiet desolate atmosphere, grey green color cast") + ", " + STYLE,
        "width": 1216, "height": 832,
    },
    "b": {
        "label": "B 海边阳台（Violet）",
        "pos": BASE + (
            ", standing at open doorway of seaside balcony, "
            "looking out at the ocean, weathered white metal railing, "
            "rusted spots, old folding chair and bamboo plant near the door, "
            "worn tile floor, calm grey sea, overcast soft light, "
            "gentle breeze moving white dress, white shirt, dark cardigan, "
            "medium shot, melancholic peaceful mood, " + STYLE),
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


def build_workflow(prompt: str, seed: int, width: int, height: int) -> dict:
    tpl = json.loads(WF_TEMPLATE.read_text(encoding="utf-8"))
    wf = {k: v for k, v in tpl.items() if not k.startswith("_")}
    params = {
        "CKPT": CKPT, "PROMPT": prompt, "NEGATIVE": NEG,
        "WIDTH": width, "HEIGHT": height, "SEED": seed,
        "STEPS": 28, "CFG": 3.0, "SAMPLER": "euler", "SCHEDULER": "normal",
        "PREFIX": "plantmilk", "CLIP_SRC": "1", "MODEL_SRC": "1",
    }
    def resolve(v):
        if isinstance(v, str) and v.startswith("$"):
            return params[v[1:]]
        if isinstance(v, list):
            return [resolve(x) for x in v]
        return v
    for node in wf.values():
        for k, val in list(node.get("inputs", {}).items()):
            node["inputs"][k] = resolve(val)
    return wf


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
                    url = f"/view?filename={urllib.parse.quote(name)}&subfolder={urllib.parse.quote(sub)}&type=output"
                    with urllib.request.urlopen(COMFY + url, timeout=30) as r:
                        return r.read()
        time.sleep(1.5)
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only", nargs="*", choices=list(SCENES))
    ap.add_argument("--seed", type=int, default=310000)
    ap.add_argument("--width", type=int, default=832)
    ap.add_argument("--height", type=int, default=1216)
    ap.add_argument("--timeout", type=int, default=300)
    args = ap.parse_args()

    keys = args.only or list(SCENES)
    for i, k in enumerate(keys):
        sc = SCENES[k]
        seed = args.seed + i * 101
        w = sc.get("width", args.width)
        h = sc.get("height", args.height)
        print(f"\n[{k}] {sc['label']}  seed={seed}  {w}x{h}")
        print("  POS:", sc["pos"][:200], "...")
        if args.dry_run:
            continue
        wf = build_workflow(sc["pos"], seed, w, h)
        pid = api_post("/prompt", {"prompt": wf, "client_id": "plantmilk-recreate"})["prompt_id"]
        t0 = time.monotonic()
        data = wait_image(pid, args.timeout)
        if not data:
            print(f"  [FAIL] 超时无图 pid={pid}")
            continue
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        target = OUT_DIR / f"{k}_plantmilk.png"
        target.write_bytes(data)
        print(f"  [OK] -> {target.name} ({time.monotonic()-t0:.1f}s, {len(data)//1024}KB)")
    print(f"\n输出目录 {OUT_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
