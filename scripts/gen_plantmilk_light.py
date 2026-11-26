# -*- coding: utf-8 -*-
"""Plant Milk (Walnut) 光影样片：10 个不同光位/光质场景。

每种场景只改「光」：光源方向、光质（硬/软）、色温、对比、介质（雾/水/尘）。
采样统一官方推荐 Euler / CFG 3 / 28 steps。

用法：
  python scripts/gen_plantmilk_light.py --dry-run
  python scripts/gen_plantmilk_light.py --only 1 4 7
  python scripts/gen_plantmilk_light.py                 # 全部 10 张
  python scripts/gen_plantmilk_light.py --seed 410000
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
WF_TEMPLATE = ROOT / "backend/workflows/sdxl_minimal.json"
OUT_DIR = ROOT / "data/outputs/plantmilk_light_20261126"

NEG = ("lowres, worst quality, bad quality, blurry, jpeg artifacts, watermark, "
       "signature, text, nsfw, nude, extra limbs, bad anatomy, deformed hands, "
       "mutation, gross proportions, out of frame, flat lighting, overexposed")

# 统一画风底座：保留水彩质感，但不压过光影
STYLE = ("masterpiece, best quality, very aesthetic, highres, "
         "painterly watercolor illustration, visible brush strokes, "
         "cinematic lighting, dramatic light and shadow, high contrast, "
         "detailed skin, detailed background")

SCENES = {
    "1": {
        "label": "百叶窗硬光条纹",
        "pos": STYLE + ", 1girl, solo, long black hair, white shirt, "
               "leaning by a tall window in a dark room, "
               "hard afternoon sunlight through venetian blinds, "
               "sharp striped light and shadow across her face and body, "
               "dust motes floating in the light beams, deep black shadows, "
               "close-up, three quarter view, quiet intimate mood",
    },
    "2": {
        "label": "黄昏海边逆光轮廓",
        "pos": STYLE + ", 1girl, solo, long blonde hair, white sundress, "
               "standing on a seaside cliff at golden hour, "
               "strong backlight from the low sun, glowing rim light on hair and shoulders, "
               "lens flare, half silhouette, warm orange sky, deep blue sea behind, "
               "wind blowing hair and dress, wide shot, cinematic",
    },
    "3": {
        "label": "教堂体积光丁达尔",
        "pos": STYLE + ", 1girl, solo, silver hair, black gothic dress, "
               "standing in the nave of an abandoned cathedral, "
               "volumetric god rays through tall broken windows, "
               "thick dust in the air, sharp light shafts cutting the darkness, "
               "chiaroscuro, tiny figure in a vast space, low angle, awe",
    },
    "4": {
        "label": "泳池水下焦散",
        "pos": STYLE + ", 1girl, solo, short blue hair, white swimsuit, "
               "submerged underwater in a clear swimming pool, "
               "caustic light patterns dancing on her skin, "
               "refracted sunlight from the surface, bubbles, deep blue green water, "
               "floating hair, looking up at the surface, dreamy, half body",
    },
    "5": {
        "label": "霓虹雨夜反射",
        "pos": STYLE + ", 1girl, solo, short pink hair, black techwear jacket, "
               "standing in a narrow rainy city street at night, "
               "pink and cyan neon signs, wet asphalt mirror reflections, "
               "strong colored rim light on her face and hair, rain streaks, "
               "cyberpunk atmosphere, medium shot, bokeh",
    },
    "6": {
        "label": "单烛光伦勃朗",
        "pos": STYLE + ", 1girl, solo, long dark red hair, white nightgown, "
               "sitting at a wooden table in a pitch dark room, "
               "single candle flame as the only light source, "
               "warm orange glow on one side of her face, deep black shadows on the other, "
               "classic chiaroscuro, Rembrandt lighting, intimate, close-up",
    },
    "7": {
        "label": "单侧窗光柔和",
        "pos": STYLE + ", 1girl, solo, brown hair in a loose bun, beige knit sweater, "
               "sitting by a large window on an overcast day, "
               "soft diffused window light from one side, "
               "gentle gradient shadow across the room, subtle catchlight in her eyes, "
               "muted earthy colors, calm mood, medium close-up, side profile",
    },
    "8": {
        "label": "森林林间光斑",
        "pos": STYLE + ", 1girl, solo, long green hair, white lace dress, "
               "walking in a dense forest at midday, "
               "dappled sunlight through the canopy, bright light spots on her dress and face, "
               "sunbeams and haze between the trees, deep green shadows, "
               "full body, low angle, magical serene mood",
    },
    "9": {
        "label": "雪原低角度反光",
        "pos": STYLE + ", 1girl, solo, long white hair, thick winter coat, red scarf, "
               "standing in an endless snow field under a low winter sun, "
               "strong bounce light from the snow below, cold blue shadows, "
               "bright white highlights, frozen breath in the air, "
               "high key, wide shot, crisp cold atmosphere",
    },
    "10": {
        "label": "舞台单束追光",
        "pos": STYLE + ", 1girl, solo, long purple hair, elegant black stage dress, "
                "standing alone on a dark theater stage, "
                "single hard spotlight from above creating a bright pool of light, "
                "everything else pitch black, dust particles in the beam, "
                "dramatic top light, strong shadows under her chin and dress, "
                "full body, low angle, theatrical",
    },
}

WIDTH, HEIGHT = 832, 1216


def api_get(path: str) -> dict:
    with urllib.request.urlopen(COMFY + path, timeout=15) as r:
        return json.load(r)


def api_post(path: str, payload: dict) -> dict:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(COMFY + path, data=data,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def build_workflow(prompt: str, seed: int) -> dict:
    tpl = json.loads(WF_TEMPLATE.read_text(encoding="utf-8"))
    wf = {k: v for k, v in tpl.items() if not k.startswith("_")}
    params = {
        "CKPT": CKPT, "PROMPT": prompt, "NEGATIVE": NEG,
        "WIDTH": WIDTH, "HEIGHT": HEIGHT, "SEED": seed,
        "STEPS": 28, "CFG": 3.0, "SAMPLER": "euler", "SCHEDULER": "normal",
        "PREFIX": "pm_light", "CLIP_SRC": "1", "MODEL_SRC": "1",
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
    ap.add_argument("--seed", type=int, default=410000)
    ap.add_argument("--timeout", type=int, default=300)
    args = ap.parse_args()

    keys = args.only or list(SCENES)
    for i, k in enumerate(keys):
        sc = SCENES[k]
        seed = args.seed + i * 101
        print(f"\n[{k}] {sc['label']}  seed={seed}  {WIDTH}x{HEIGHT}")
        if args.dry_run:
            print("  POS:", sc["pos"][:160], "...")
            continue
        wf = build_workflow(sc["pos"], seed)
        pid = api_post("/prompt", {"prompt": wf, "client_id": "plantmilk-light"})["prompt_id"]
        t0 = time.monotonic()
        data = wait_image(pid, args.timeout)
        if not data:
            print(f"  [FAIL] 超时无图 pid={pid}")
            continue
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        target = OUT_DIR / f"{int(k):02d}.png"
        target.write_bytes(data)
        print(f"  [OK] -> {target.name} ({time.monotonic()-t0:.1f}s, {len(data)//1024}KB)")
    print(f"\n输出目录 {OUT_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
