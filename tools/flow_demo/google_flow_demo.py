"""Google Flow 本地持久化登录态高并发自动化工具（Nano Banana 3 · 异步多 Tab + 积分核算）。

核心架构：
1. 登录态物理隔离在 ~/.google_flow_submit/profile（严禁落入任何 Git 仓库）；
2. `login` 使用本机纯净原生 Chrome 启动独立 Profile，规避 Google 账号登录风控；
3. `credits` 默认 headless 拦截官方 RPC（nzlxg + HTrJv），秒级核算账户实时积分、刷新时间及图片/视频全模型可生成数量；
4. `generate` / `download` / `batch` 采用 `playwright.async_api` 异步多 Tab 并发管线：
   - 默认 headless 极速启动（可选 `--headed` 显示窗口），配置只执行一次共享给全部工作 Tab；
   - 多个不同 Prompt 并发打开多个项目 Tab 并行提交，通过监听 `as29s` RPC 精准匹配 `(media_id, prompt)` + 全局 `claimed_ids` 去重认领，杜绝并发串台；
   - 谁先出图谁立刻并发触发 `More options -> Download -> 2K/4K/8K (focus + Enter)` 原子暂存下载与 PIL 硬门禁校验。
"""

from __future__ import annotations

import argparse
import asyncio
import datetime
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from PIL import Image

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("google_flow_demo")

_ENV_HOME = os.environ.get("GOOGLE_FLOW_HOME", "").strip()
HOME_DIR = (Path(_ENV_HOME) if _ENV_HOME else (Path.home() / ".google_flow_submit")).expanduser().resolve()
PROFILE_DIR = HOME_DIR / "profile"

FLOW_URL = "https://flow.google.com/"
FLOW_ENTRY_URL_RE = re.compile(r"^https://flow\.google\.com(?:/[^\s]*)?$")
PROJECT_URL_RE = re.compile(r"^https://flow\.google\.com/project/[A-Za-z0-9-]+/?(?:\?.*)?$")
MEDIA_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,128}$")

CHROME_CANDIDATES = [
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    Path(os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe")),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
]

SUPPORTED_IMAGE_MODELS = (
    "Nano Banana 3",
    "Nano Banana 2.1",
    "Nano Banana 2 Lite",
    "Nano Banana Pro",
)

SUPPORTED_RATIOS: dict[str, float] = {
    "8:1": 8.0 / 1.0,
    "4:1": 4.0 / 1.0,
    "21:9": 21.0 / 9.0,
    "16:9": 16.0 / 9.0,
    "3:2": 3.0 / 2.0,
    "4:3": 4.0 / 3.0,
    "5:4": 5.0 / 4.0,
    "1:8": 1.0 / 8.0,
    "1:4": 1.0 / 4.0,
    "9:16": 9.0 / 16.0,
    "2:3": 2.0 / 3.0,
    "3:4": 3.0 / 4.0,
    "4:5": 4.0 / 5.0,
    "1:1": 1.0 / 1.0,
}

DOWNLOAD_TIERS: dict[str, dict[str, Any]] = {
    "2K": {"menu_match": "2K", "min_long_edge": 2000, "timeout_ms": 180_000},
    "4K": {"menu_match": "4K", "min_long_edge": 3840, "timeout_ms": 300_000},
    "8K": {"menu_match": "8K", "min_long_edge": 7000, "timeout_ms": 420_000},
}

VALID_THINKING_LEVELS = ("Low", "Medium", "High")
MAX_IMAGE_BYTES = 250 * 1024 * 1024
TIER_NAMES = {1: "FREE/PLUS", 2: "PRO", 3: "ULTRA"}


@dataclass
class ImageInspection:
    path: str
    width: int
    height: int
    long_edge: int
    aspect_ratio: float
    file_bytes: int
    format: str
    sharpness_laplacian: float
    passed_resolution: bool
    passed_aspect: bool


# ===== Pure Security / Validation / Parsing Helpers =====

def ensure_safe_profile_dir(profile_dir: Path) -> None:
    """严禁将持久化浏览器登录态存入任何 Git 仓库内部。"""
    resolved = profile_dir.expanduser().resolve()
    for anc in (resolved, *resolved.parents):
        if (anc / ".git").exists():
            raise RuntimeError(
                f"拒绝在 Git 仓库内存放浏览器登录态: {resolved}（发现 .git 于 {anc}）。"
                "请将 GOOGLE_FLOW_HOME 设置到仓库外部路径。"
            )


def validate_flow_entry_url(url: str) -> str:
    clean = (url or "").strip()
    if not clean or clean.startswith("-") or not FLOW_ENTRY_URL_RE.match(clean):
        raise ValueError(
            f"非法的 Flow 登录入口地址: {url!r}。仅允许 https://flow.google.com/ 域下地址。"
        )
    return clean


def validate_project_url(url: str) -> str:
    clean = (url or "").strip()
    if not PROJECT_URL_RE.match(clean):
        raise ValueError(
            f"非法的 Flow 项目地址: {url!r}。须为 https://flow.google.com/project/<id> 格式。"
        )
    return clean.split("?")[0].rstrip("/")


def validate_media_id(media_id: str) -> str:
    clean = (media_id or "").strip()
    if not MEDIA_ID_RE.match(clean):
        raise ValueError(f"非法的 media_id: {media_id!r}")
    return clean


def resolve_safe_output_path(out_dir: Path, rel_filename: str) -> Path:
    """将批处理配置中的相对文件名收口至 out_dir 内部，严防绝对路径与 ../ 穿越。"""
    raw = (rel_filename or "").strip()
    if not raw or Path(raw).is_absolute():
        raise ValueError(f"非法的相对输出文件名: {rel_filename!r}")
    base = out_dir.resolve()
    target = (base / raw).resolve()
    if target == base or not target.is_relative_to(base):
        raise ValueError(f"输出路径越界 {out_dir}: {rel_filename!r}")
    return target


def normalize_ratio(ratio: str) -> str:
    clean = ratio.strip()
    if clean not in SUPPORTED_RATIOS:
        raise ValueError(f"不支持的比例 {ratio!r}，可选: {', '.join(SUPPORTED_RATIOS)}")
    return clean


def normalize_download_tier(tier: str) -> str:
    clean = tier.strip().upper()
    if clean not in DOWNLOAD_TIERS:
        raise ValueError(f"不支持的下载清晰度 {tier!r}，可选: {', '.join(DOWNLOAD_TIERS)}")
    return clean


def normalize_model(model: str) -> str:
    clean = model.strip()
    for m in SUPPORTED_IMAGE_MODELS:
        if clean.lower() == m.lower():
            return m
    raise ValueError(f"不支持的图片模型 {model!r}，可选: {', '.join(SUPPORTED_IMAGE_MODELS)}")


def normalize_thinking(level: str) -> str:
    clean = level.strip().capitalize()
    if clean not in VALID_THINKING_LEVELS:
        raise ValueError(f"不支持的 Thinking level {level!r}，可选: {', '.join(VALID_THINKING_LEVELS)}")
    return clean


def build_agent_prompt(prompt: str, ratio: str) -> str:
    ratio = normalize_ratio(ratio)
    clean = re.sub(r"\s+", " ", prompt).strip()
    if not clean:
        raise ValueError("提示词不能为空。")
    prefix_re = re.compile(r"^(?:generate|create|draw|make|render)\b", re.IGNORECASE)
    if prefix_re.match(clean):
        return clean
    qualifier = "ultra-wide " if SUPPORTED_RATIOS[ratio] >= 2.0 else ""
    return f"Generate 1 {qualifier}{ratio} photograph: {clean}"


def resolve_output_path_by_format(dest_path: Path, actual_format: str) -> Path:
    fmt_map = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}
    real_ext = fmt_map.get((actual_format or "").upper())
    if not real_ext:
        return dest_path
    cur_ext = dest_path.suffix.lower()
    if real_ext == ".jpg" and cur_ext in (".jpg", ".jpeg"):
        return dest_path
    if cur_ext == real_ext:
        return dest_path
    return dest_path.with_suffix(real_ext)


def _compute_laplacian_from_pil(im: Image.Image) -> float:
    import numpy as np

    im_gray = im.convert("L")
    if max(im_gray.size) > 2048:
        im_gray.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
    arr = np.asarray(im_gray, dtype=np.float32)
    if arr.shape[0] < 3 or arr.shape[1] < 3:
        return 0.0
    lap = (
        arr[:-2, 1:-1]
        + arr[2:, 1:-1]
        + arr[1:-1, :-2]
        + arr[1:-1, 2:]
        - 4.0 * arr[1:-1, 1:-1]
    )
    return float(lap.var())


def inspect_downloaded_image(
    image_path: Path,
    expected_tier: str,
    expected_ratio: str,
    aspect_rel_tolerance: float = 0.06,
) -> ImageInspection:
    tier_cfg = DOWNLOAD_TIERS[normalize_download_tier(expected_tier)]
    target_ar = SUPPORTED_RATIOS[normalize_ratio(expected_ratio)]
    if not image_path.is_file():
        raise FileNotFoundError(f"未找到下载文件: {image_path}")
    size_bytes = image_path.stat().st_size
    if size_bytes <= 0 or size_bytes > MAX_IMAGE_BYTES:
        raise ValueError(f"文件体积异常: {size_bytes} bytes ({image_path})")

    with Image.open(image_path) as im_chk:
        im_chk.verify()
    with Image.open(image_path) as im:
        w, h = im.size
        fmt = im.format or "UNKNOWN"
        sharp = _compute_laplacian_from_pil(im)

    long_edge = max(w, h)
    ar = w / float(h) if h > 0 else 0.0
    passed_res = long_edge >= tier_cfg["min_long_edge"]
    rel_err = abs(ar - target_ar) / target_ar if target_ar > 0 else 1.0
    passed_ar = rel_err <= aspect_rel_tolerance

    return ImageInspection(
        path=str(image_path),
        width=w,
        height=h,
        long_edge=long_edge,
        aspect_ratio=round(ar, 4),
        file_bytes=size_bytes,
        format=fmt,
        sharpness_laplacian=round(sharp, 2),
        passed_resolution=passed_res,
        passed_aspect=passed_ar,
    )


def finalize_staged_download(
    staging_path: Path,
    dest_path: Path,
    expected_tier: str,
    expected_ratio: str,
    strict_aspect: bool = True,
) -> ImageInspection:
    tier_cfg = DOWNLOAD_TIERS[normalize_download_tier(expected_tier)]
    try:
        insp = inspect_downloaded_image(
            staging_path,
            expected_tier=expected_tier,
            expected_ratio=expected_ratio,
        )
        if not insp.passed_resolution:
            raise RuntimeError(
                f"清晰度硬校验未通过: 期望 {expected_tier}（长边>={tier_cfg['min_long_edge']}px），实际仅 {insp.width}x{insp.height}"
            )
        if strict_aspect and not insp.passed_aspect:
            raise RuntimeError(
                f"比例硬校验未通过: 期望 {expected_ratio}（{SUPPORTED_RATIOS[expected_ratio]:.3f}），实际 {insp.aspect_ratio:.3f}"
            )
        final_path = resolve_output_path_by_format(dest_path, insp.format)
        final_path.parent.mkdir(parents=True, exist_ok=True)
        os.replace(staging_path, final_path)
        insp.path = str(final_path)
        return insp
    finally:
        staging_path.unlink(missing_ok=True)


def evaluate_chat_error_retry(
    baseline_err_count: int,
    current_err_count: int,
    retries_used: int,
    max_retries: int = 1,
) -> tuple[str, int, int]:
    if current_err_count <= baseline_err_count:
        return "none", baseline_err_count, retries_used
    if retries_used < max_retries:
        return "retry", current_err_count, retries_used + 1
    return "fail", current_err_count, retries_used


# ===== Google Flow batchexecute RPC Parsers (Credits, Pricing, Media Attribution) =====

def parse_batchexecute_payloads(body: str) -> list[tuple[str, Any]]:
    """解析 Google batchexecute 响应体中的全部 (rpc_id, json_payload) 对。"""
    results: list[tuple[str, Any]] = []
    for raw_line in (body or "").splitlines():
        line = raw_line.strip()
        if not line.startswith("[["):
            continue
        try:
            outer = json.loads(line)
        except Exception:
            continue
        if not isinstance(outer, list):
            continue
        for entry in outer:
            if isinstance(entry, list) and len(entry) >= 3 and entry[0] == "wrb.fr" and isinstance(entry[2], str):
                try:
                    results.append((str(entry[1]), json.loads(entry[2])))
                except Exception:
                    continue
    return results


def parse_credits_rpc(payload: Any) -> dict[str, Any]:
    """解析 nzlxg RPC 载荷：[credits, ?, tier, ..., [reset_epoch_sec, nanos]]。"""
    if not isinstance(payload, list) or len(payload) < 3 or isinstance(payload[0], bool) or not isinstance(payload[0], int):
        raise ValueError(f"无法解析 nzlxg 积分载荷: {payload!r}")
    credits = int(payload[0])
    tier = int(payload[2]) if isinstance(payload[2], int) else 1
    reset_ts: int | None = None
    reset_iso: str | None = None
    if len(payload) > 6 and isinstance(payload[6], list) and payload[6] and isinstance(payload[6][0], int):
        reset_ts = int(payload[6][0])
        reset_iso = datetime.datetime.fromtimestamp(reset_ts).strftime("%Y-%m-%d %H:%M:%S")
    return {
        "credits": credits,
        "tier": tier,
        "tier_name": TIER_NAMES.get(tier, f"TIER_{tier}"),
        "reset_timestamp": reset_ts,
        "reset_local": reset_iso,
    }


def _extract_tier_cost(tier_pricing: Any, target_tier: int) -> int | None:
    """从 HTrJv 变体的 tier_pricing 数组中提取目标档位积分单价；不可用返回 None。"""
    if not isinstance(tier_pricing, list):
        return None
    for entry in tier_pricing:
        if isinstance(entry, list) and len(entry) >= 2 and entry[0] == target_tier:
            val = entry[1]
            if isinstance(val, list) and val and isinstance(val[0], list) and len(val[0]) >= 2 and isinstance(val[0][1], int):
                return int(val[0][1])
            return None
    return None


def parse_model_pricing_rpc(payload: Any, target_tier: int = 3) -> dict[str, list[dict[str, Any]]]:
    """解析 HTrJv RPC 中的图片（data[5]）与视频（data[4]）全模型官方积分单价。"""
    if not isinstance(payload, list) or not payload or not isinstance(payload[0], list) or len(payload[0]) < 6:
        raise ValueError("无法解析 HTrJv 模型定价载荷。")
    root = payload[0]
    images: list[dict[str, Any]] = []
    videos: list[dict[str, Any]] = []

    for group in root[5] or []:
        if not isinstance(group, list) or len(group) < 2:
            continue
        gname = str(group[0]).strip()
        for v in group[1] or []:
            if not isinstance(v, list) or len(v) < 5:
                continue
            cost = _extract_tier_cost(v[4], target_tier)
            if cost is None:
                continue
            images.append({"group": gname, "variant": str(v[0]), "cost": cost})

    for group in root[4] or []:
        if not isinstance(group, list) or len(group) < 2:
            continue
        gname = str(group[0]).strip()
        for v in group[1] or []:
            if not isinstance(v, list) or len(v) < 5:
                continue
            cost = _extract_tier_cost(v[4], target_tier)
            if cost is None:
                continue
            dur = v[16] if len(v) > 16 and isinstance(v[16], int) else None
            videos.append({"group": gname, "variant": str(v[0]), "duration_s": dur, "cost": cost})

    return {"images": images, "videos": videos}


def summarize_credit_capacity(credits: int, pricing: dict[str, list[dict[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
    """根据当前积分余额与官方价目表，核算常用图片/视频模型的精确可生成数量。"""
    def calc_count(cost: int) -> int | str:
        return "不扣积分（受公平使用限额约束）" if cost == 0 else (credits // cost)

    img_rows: list[dict[str, Any]] = []
    for row in pricing.get("images", []):
        img_rows.append({
            "name": row["group"],
            "variant": row["variant"],
            "cost_per_item": row["cost"],
            "max_count": calc_count(row["cost"]),
        })

    # 提炼核心视频档位（过滤重复的 t2v/i2v/r2v 同价变体，突出代表档位）
    video_targets = [
        ("Veo 3.1 - Lite (4s/6s/8s · 720p→1080p)", "veo_3_1_t2v_lite"),
        ("Veo 3.1 - 1080P 超分", "veo_3_1_upsampler_1080p"),
        ("Veo 3.1 - 4K 超分 (ULTRA 专属)", "veo_3_1_upsampler_4k"),
        ("Omni 1.2 Flash · 3s (720p→1080p)", "macaron_cookie_t2v_3s"),
        ("Omni 1.2 Flash · 5s (720p→1080p)", "macaron_cookie_t2v_5s"),
        ("Omni 1.2 Flash · 8s (720p→1080p)", "macaron_cookie_t2v_8s"),
        ("Omni 1.2 Flash · 10s (720p→1080p)", "macaron_cookie_t2v_10s"),
        ("Omni 1.2 Flash · 15s (720p→1080p)", "macaron_cookie_t2v_15s"),
        ("Omni 1.2 Flash · 8s 草稿 (360p)", "macaron_cookie_t2v_8s_360p"),
        ("Omni 1.2 Flash · 视频编辑 (Edit)", "macaron_cookie_edit"),
    ]
    by_variant = {r["variant"]: r for r in pricing.get("videos", [])}
    vid_rows: list[dict[str, Any]] = []
    for label, vkey in video_targets:
        if vkey in by_variant:
            cost = by_variant[vkey]["cost"]
            vid_rows.append({
                "name": label,
                "variant": vkey,
                "cost_per_item": cost,
                "max_count": calc_count(cost),
            })
    return {"images": img_rows, "videos": vid_rows}


def extract_media_prompt_from_as29s(payload: Any) -> tuple[str, str] | None:
    """从 as29s RPC 载荷提取 (media_id, prompt_text)，用于多 Tab 并发时的精确成品归属匹配。"""
    if not isinstance(payload, list) or not payload or not isinstance(payload[0], str):
        return None
    mid = payload[0].strip()
    if not MEDIA_ID_RE.match(mid):
        return None
    # 深度搜寻最长的自然语言字符串作为生成提示词
    best = ""

    def walk(node: Any) -> None:
        nonlocal best
        if isinstance(node, str):
            s = node.strip()
            has_text = (" " in s) or bool(re.search(r"[\u4e00-\u9fff]{4,}", s))
            if len(s) > len(best) and has_text and not s.startswith("http"):
                best = s
        elif isinstance(node, list):
            for ch in node:
                walk(ch)

    walk(payload[1:])
    return (mid, best) if best else None


def prompt_similarity_score(expected_prompt: str, observed_prompt: str) -> float:
    """计算两个英文/中文提示词的词元重叠率（0.0~1.0），用于并发多 Tab 精确归属认领。"""
    tok = lambda s: set(re.findall(r"[a-z0-9]{3,}|[\u4e00-\u9fff]{2,}", (s or "").lower()))
    a = tok(expected_prompt)
    b = tok(observed_prompt)
    if not a or not b:
        return 0.0
    return len(a & b) / float(min(len(a), len(b)))


def find_browser_exe() -> Path:
    for cand in CHROME_CANDIDATES:
        if cand.is_file():
            return cand
    raise FileNotFoundError("未找到本机安装的 Chrome 或 Edge 浏览器。")


def preflight_batch_spec(spec: dict[str, Any], out_dir: Path) -> list[dict[str, Any]]:
    items = spec.get("items")
    if not isinstance(items, list) or not items:
        raise ValueError("spec.items 必须为非空数组。")
    default_tier = normalize_download_tier(spec.get("tier", "4K"))
    seen_targets: set[Path] = set()
    validated: list[dict[str, Any]] = []

    for item in items:
        item_id = str(item["id"]).strip()
        title = str(item["title"]).strip()
        item_tier = normalize_download_tier(item.get("tier", default_tier))
        dest_file = resolve_safe_output_path(out_dir, item["filename"])
        if dest_file in seen_targets:
            raise ValueError(f"批处理输出路径重复: {dest_file}")
        seen_targets.add(dest_file)

        existing_id = item.get("existing_media_id")
        if existing_id:
            existing_id = validate_media_id(existing_id)
        elif not str(item.get("prompt", "")).strip():
            raise ValueError(f"任务 {item_id!r} 缺少 prompt 且未指定 existing_media_id。")

        extras = []
        for extra in item.get("extra_tiers", []):
            etier = normalize_download_tier(extra["tier"])
            epath = resolve_safe_output_path(out_dir, extra["filename"])
            if epath in seen_targets:
                raise ValueError(f"批处理附加输出路径重复: {epath}")
            seen_targets.add(epath)
            extras.append({"tier": etier, "dest": epath})

        validated.append({
            "id": item_id,
            "title": title,
            "prompt": str(item.get("prompt", "")),
            "existing_media_id": existing_id,
            "tier": item_tier,
            "dest": dest_file,
            "extras": extras,
        })
    return validated


def _write_manifest_atomic(manifest_path: Path, payload: dict[str, Any]) -> None:
    tmp_fd, tmp_name = tempfile.mkstemp(prefix=".manifest_", suffix=".json", dir=str(manifest_path.parent))
    os.close(tmp_fd)
    tmp_path = Path(tmp_name)
    try:
        tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp_path, manifest_path)
    finally:
        tmp_path.unlink(missing_ok=True)


# ===== Async Playwright Core (Multi-Tab Concurrent Pipeline) =====

async def open_flow_context_async(playwright_inst: Any, headless: bool = True):
    ensure_safe_profile_dir(PROFILE_DIR)
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    exe = find_browser_exe()
    channel = "msedge" if "msedge" in exe.name.lower() else "chrome"
    try:
        return await playwright_inst.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR),
            channel=channel,
            headless=headless,
            viewport={"width": 1440, "height": 900},
            ignore_default_args=["--enable-automation"],
            args=[
                "--disable-blink-features=AutomationControlled",
                "--window-position=80,50",
            ],
            accept_downloads=True,
        )
    except Exception as exc:
        raise RuntimeError(
            f"启动持久化浏览器失败（若刚运行过 login_flow.bat，请先关闭该 Chrome 窗口以释放 Profile 锁）: {exc}"
        ) from exc


async def ensure_logged_in_async(page: Any, project_url: str, timeout_s: int = 45, max_nav_retries: int = 3) -> None:
    last_err: Exception | None = None
    for attempt in range(1, max_nav_retries + 1):
        try:
            await page.goto(project_url, wait_until="domcontentloaded", timeout=45_000)
            last_err = None
            break
        except Exception as exc:
            last_err = exc
            log.warning("第 %d/%d 次导航 Flow 失败 (%s)，稍后重试...", attempt, max_nav_retries, exc)
            await asyncio.sleep(2.0 * attempt)
    if last_err is not None:
        raise last_err

    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if "accounts.google.com" in page.url:
            raise RuntimeError("Google Flow 登录态已失效，请重新运行 login_flow.bat 完成登录。")
        if await page.locator("button[aria-label='Agent settings']").count() > 0:
            await asyncio.sleep(0.4)
            return
        await asyncio.sleep(0.3)
    raise TimeoutError(f"等待 Flow 项目工作台就绪超时（当前 URL: {page.url}）。")


async def configure_image_defaults_async(
    page: Any,
    model: str = "Nano Banana 3",
    ratio: str = "21:9",
    outputs: int = 1,
    gen_resolution: str = "2k",
    thinking: str = "Medium",
) -> None:
    model = normalize_model(model)
    ratio = normalize_ratio(ratio)
    thinking = normalize_thinking(thinking)
    if outputs not in (1, 2, 3, 4):
        raise ValueError("outputs 必须为 1~4。")
    gen_res_label = gen_resolution.strip().lower()
    if gen_res_label not in ("1k", "2k"):
        raise ValueError("生成阶段 resolution 仅支持 1k 或 2k。")

    agent_panel = page.locator("flow-agent-panel")
    await agent_panel.locator("button[aria-label='Agent settings']").first.click()
    img_def = agent_panel.get_by_text("Image defaults", exact=False).first
    await img_def.wait_for(state="visible", timeout=8_000)
    await img_def.click()
    ar_btn = agent_panel.locator("button[aria-label^='Aspect ratio']").first
    await ar_btn.wait_for(state="visible", timeout=8_000)

    await agent_panel.get_by_text(model, exact=False).first.click()
    ar_label = (await ar_btn.get_attribute("aria-label")) or ""
    if ratio not in ar_label:
        await ar_btn.click()
        opt = page.locator("[role='menuitemradio']", has_text=re.compile(rf"^{re.escape(ratio)}\b")).first
        await opt.wait_for(state="visible", timeout=6_000)
        await opt.click()

    panel_buttons = agent_panel.locator("button")
    await panel_buttons.filter(has_text=re.compile(rf"^x{outputs}$", re.IGNORECASE)).first.click()
    await panel_buttons.filter(has_text=re.compile(rf"^{gen_res_label}$", re.IGNORECASE)).first.click()
    await panel_buttons.filter(has_text=re.compile(rf"^{thinking}$", re.IGNORECASE)).first.click()

    final_ar = (await ar_btn.get_attribute("aria-label")) or ""
    if ratio not in final_ar:
        raise RuntimeError(f"Flow 未确认比例 {ratio}（当前显示: {final_ar!r}）")

    for _ in range(2):
        back = agent_panel.locator("button[aria-label='Back']").first
        if await back.count() > 0:
            await back.click()
            await asyncio.sleep(0.2)

    log.info("已确认 Flow 全局参数: model=%s, ratio=%s, x%d, %s, thinking=%s", model, ratio, outputs, gen_res_label, thinking)


async def _list_media_ids_async(page: Any) -> list[str]:
    return await page.evaluate(
        """() => [...document.querySelectorAll('img[data-media-id]')].map(img => img.getAttribute('data-media-id')).filter(Boolean)"""
    )


async def _count_chat_errors_async(page: Any) -> int:
    return int(
        await page.evaluate(
            """() => {
                const txt = document.querySelector('flow-chat-scroller')?.innerText || '';
                const matches = txt.match(/Something went wrong/gi);
                return matches ? matches.length : 0;
            }"""
        )
    )


async def generate_single_image_async(
    page: Any,
    prompt: str,
    ratio: str,
    claimed_ids: set[str],
    claim_lock: asyncio.Lock,
    timeout_s: int = 180,
) -> str:
    """事件驱动 + 高频快轮询提交单次出图，并发多 Tab 下通过 as29s RPC 提示词匹配精确认领 media_id。"""
    before_ids = set(await _list_media_ids_async(page))
    baseline_err_count = await _count_chat_errors_async(page)
    retries_used = 0
    full_prompt = build_agent_prompt(prompt, ratio)

    # 监听本页 batchexecute RPC 中的 as29s 实时捕获 (media_id, prompt) 映射，避免多 Tab 并行认领串台
    rpc_candidates: list[tuple[str, str]] = []
    rpc_tasks: set[asyncio.Task[Any]] = set()

    async def _handle_resp(resp: Any) -> None:
        if resp.status != 200 or "batchexecute" not in resp.url:
            return
        try:
            body = await resp.text()
            for rpc_id, payload in parse_batchexecute_payloads(body):
                if rpc_id == "as29s":
                    pair = extract_media_prompt_from_as29s(payload)
                    if pair:
                        rpc_candidates.append(pair)
        except Exception:
            pass

    def _on_resp_sync(resp: Any) -> None:
        if "batchexecute" in resp.url:
            t = asyncio.create_task(_handle_resp(resp))
            rpc_tasks.add(t)
            t.add_done_callback(rpc_tasks.discard)

    page.on("response", _on_resp_sync)
    try:
        editor = page.locator("flow-base-prompt-box [role='textbox'], [contenteditable='true'][role='textbox']").first
        await editor.wait_for(state="visible", timeout=15_000)
        await editor.click()
        await page.keyboard.press("Control+A")
        await page.keyboard.press("Backspace")
        await page.keyboard.insert_text(full_prompt)

        gen_btn = page.locator("button[aria-label='Start generation']").first
        await gen_btn.wait_for(state="visible", timeout=10_000)
        if await gen_btn.is_disabled():
            raise RuntimeError("Start generation 按钮处于禁用状态，请检查提示词输入或账户额度。")
        await gen_btn.focus()
        await page.keyboard.press("Enter")
        t_submit = time.monotonic()
        log.info("已提交生成任务（真实 Enter），并发监听出图...")

        deadline = t_submit + timeout_s
        while time.monotonic() < deadline:
            await asyncio.sleep(0.8)

            # 1. 优先用 as29s RPC 精准匹配本 Tab 提交的 Prompt
            for cand_id, cand_prompt in list(rpc_candidates):
                if cand_id in before_ids:
                    continue
                score = prompt_similarity_score(full_prompt, cand_prompt)
                if score >= 0.45:
                    claimed = False
                    async with claim_lock:
                        if cand_id not in claimed_ids:
                            claimed_ids.add(cand_id)
                            claimed = True
                    if claimed:
                        # 锁外等待对应 tile 挂入 DOM，避免阻塞其他并发 Tab 认领
                        tile = page.locator(f"flow-grid-tile-container:has([data-media-id='{cand_id}'])").first
                        try:
                            await tile.wait_for(state="visible", timeout=15_000)
                        except Exception:
                            pass
                        log.info(
                            "RPC 精准认领成品: media_id=%s (匹配度=%.2f, 耗时=%.1fs)",
                            cand_id,
                            score,
                            time.monotonic() - t_submit,
                        )
                        return validate_media_id(cand_id)

            # 2. 兜底：单任务或 RPC 未命中时，按 DOM 新增差量认领未被占用的 media_id
            snap = await page.evaluate(
                """(before) => {
                    const bset = new Set(before);
                    const imgs = [...document.querySelectorAll('img[data-media-id]')].map(img => ({
                        id: img.getAttribute('data-media-id'),
                        nw: img.naturalWidth,
                        nh: img.naturalHeight,
                        complete: img.complete,
                        alt: img.getAttribute('alt') || ''
                    })).filter(x => x.id && !bset.has(x.id));
                    const txt = document.querySelector('flow-chat-scroller')?.innerText || '';
                    const matches = txt.match(/Something went wrong/gi);
                    return { imgs, errCount: matches ? matches.length : 0, chatTail: txt.slice(-240) };
                }""",
                list(before_ids),
            )
            ready = [x for x in snap["imgs"] if x["complete"] and x["nw"] > 200]
            if ready and (time.monotonic() - t_submit) > 6.0:
                # 若只有 1 个未认领或匹配度高，直接原子认领
                for item in ready:
                    cid = item["id"]
                    async with claim_lock:
                        if cid not in claimed_ids:
                            claimed_ids.add(cid)
                            log.info(
                                "DOM 差量认领成品: media_id=%s (%dx%d, 耗时=%.1fs)",
                                cid,
                                item["nw"],
                                item["nh"],
                                time.monotonic() - t_submit,
                            )
                            return validate_media_id(cid)

            action, baseline_err_count, retries_used = evaluate_chat_error_retry(
                baseline_err_count, int(snap["errCount"]), retries_used, max_retries=3
            )
            if action == "retry":
                try_btn = page.locator("flow-agent-panel button:has-text('Try again')").last
                if await try_btn.count() > 0:
                    log.warning("检测到 Flow 新增瞬时报错（计数=%d，重试 %d/3），等待 3s 后重试...", baseline_err_count, retries_used)
                    await asyncio.sleep(3.0)
                    await try_btn.click()
                    await asyncio.sleep(2.0)
                    continue
                raise RuntimeError(f"Flow 生成返回错误且无重试按钮: {snap['chatTail'][-160:]}")
            if action == "fail":
                raise RuntimeError(f"Flow 生成重试后仍报错: {snap['chatTail'][-160:]}")

        raise TimeoutError(f"等待 Flow 出图超时（>{timeout_s}s）。")
    finally:
        page.remove_listener("response", _on_resp_sync)
        for t in list(rpc_tasks):
            t.cancel()
        if rpc_tasks:
            await asyncio.gather(*list(rpc_tasks), return_exceptions=True)


async def download_media_by_id_async(
    page: Any,
    media_id: str,
    dest_path: Path,
    tier: str = "4K",
    expected_ratio: str = "21:9",
    strict_aspect: bool = True,
) -> ImageInspection:
    media_id = validate_media_id(media_id)
    tier = normalize_download_tier(tier)
    tier_cfg = DOWNLOAD_TIERS[tier]
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()

    await page.keyboard.press("Escape")
    tile = page.locator(f"flow-grid-tile-container:has([data-media-id='{media_id}'])").first
    await tile.wait_for(state="visible", timeout=20_000)
    await tile.scroll_into_view_if_needed()

    dl_trigger = page.locator(
        ".cdk-overlay-pane [role='menuitem']",
        has_text=re.compile(r"Download|下载|下載", re.IGNORECASE),
    ).first

    opened = False
    for attempt in range(1, 4):
        try:
            await tile.hover()
            more_btn = tile.locator("button[aria-label='More options'], button:has-text('more_vert')").first
            await more_btn.wait_for(state="visible", timeout=6_000)
            await more_btn.click(force=(attempt > 1))
            await dl_trigger.wait_for(state="visible", timeout=3_000)
            opened = True
            break
        except Exception as exc:
            log.warning("第 %d 次展开 More options 菜单异常 (media_id=%s): %s", attempt, media_id, exc)
            await page.keyboard.press("Escape")
            await asyncio.sleep(0.3)
    if not opened:
        raise RuntimeError(f"无法为 media_id={media_id} 展开 More options 下载菜单。")

    await dl_trigger.hover()
    try:
        await dl_trigger.click()
    except Exception:
        pass

    tier_item = page.locator(
        ".cdk-overlay-pane [role='menuitem'], .cdk-overlay-pane button",
        has_text=re.compile(rf"^{re.escape(tier_cfg['menu_match'])}\b", re.IGNORECASE),
    ).last
    await tier_item.wait_for(state="visible", timeout=10_000)
    disabled = (await tier_item.is_disabled()) or ((await tier_item.get_attribute("aria-disabled")) == "true")
    if disabled:
        raise RuntimeError(f"下载选项 {tier} 当前不可用（disabled）。")

    log.info("触发 %s 原图下载 (media_id=%s)...", tier, media_id)
    async with page.expect_download(timeout=tier_cfg["timeout_ms"]) as dl_info:
        await tier_item.focus()
        await page.keyboard.press("Enter")
    download = await dl_info.value

    dl_err = await download.failure()
    if dl_err:
        raise RuntimeError(f"浏览器下载失败 (media_id={media_id}): {dl_err}")

    suggested = download.suggested_filename or f"{media_id}.jpg"
    ext = Path(suggested).suffix.lower()
    if ext not in (".png", ".jpg", ".jpeg", ".webp"):
        ext = ".bin"

    tmp_fd, tmp_name = tempfile.mkstemp(prefix=".flow_dl_", suffix=ext, dir=str(dest_path.parent))
    os.close(tmp_fd)
    staging_path = Path(tmp_name)
    try:
        await download.save_as(str(staging_path))
        await page.keyboard.press("Escape")
        insp = finalize_staged_download(
            staging_path=staging_path,
            dest_path=dest_path,
            expected_tier=tier,
            expected_ratio=expected_ratio,
            strict_aspect=strict_aspect,
        )
    finally:
        staging_path.unlink(missing_ok=True)

    log.info(
        "完成 %s 下载校验: %s -> %dx%d (%.2f MB, 耗时=%.1fs)",
        tier,
        Path(insp.path).name,
        insp.width,
        insp.height,
        insp.file_bytes / (1024 * 1024),
        time.monotonic() - t0,
    )
    return insp


async def fetch_credits_report_async(project_url: str, headless: bool = True) -> dict[str, Any]:
    """静默抓取官方 RPC（nzlxg + HTrJv），返回账户实时积分与全模型可生成数量核算表。"""
    from playwright.async_api import async_playwright

    captured: dict[str, Any] = {}
    got_both = asyncio.Event()

    async with async_playwright() as p:
        ctx = await open_flow_context_async(p, headless=headless)
        try:
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()

            pending_tasks: set[asyncio.Task[Any]] = set()

            async def _on_resp(resp: Any) -> None:
                if resp.status != 200 or "batchexecute" not in resp.url:
                    return
                try:
                    body = await resp.text()
                    for rpc_id, payload in parse_batchexecute_payloads(body):
                        if rpc_id in ("nzlxg", "HTrJv"):
                            captured[rpc_id] = payload
                    if "nzlxg" in captured and "HTrJv" in captured:
                        got_both.set()
                except Exception:
                    pass

            def _schedule_resp(r: Any) -> None:
                if "batchexecute" in r.url:
                    t = asyncio.create_task(_on_resp(r))
                    pending_tasks.add(t)
                    t.add_done_callback(pending_tasks.discard)

            page.on("response", _schedule_resp)
            try:
                await ensure_logged_in_async(page, project_url)
                if not got_both.is_set():
                    try:
                        await asyncio.wait_for(got_both.wait(), timeout=6.0)
                    except asyncio.TimeoutError:
                        try:
                            await page.locator("flow-agent-panel button[aria-label='Agent settings']").first.click()
                            await asyncio.wait_for(got_both.wait(), timeout=8.0)
                        except Exception:
                            pass
            finally:
                page.remove_listener("response", _schedule_resp)
                if pending_tasks:
                    await asyncio.gather(*list(pending_tasks), return_exceptions=True)
        finally:
            await ctx.close()

    if "nzlxg" not in captured:
        raise RuntimeError("未能从 Google Flow 捕获到积分 RPC（nzlxg），请确认登录态有效。")
    credit_info = parse_credits_rpc(captured["nzlxg"])
    pricing = parse_model_pricing_rpc(captured["HTrJv"], target_tier=credit_info["tier"]) if "HTrJv" in captured else {"images": [], "videos": []}
    capacity = summarize_credit_capacity(credit_info["credits"], pricing)
    return {
        "ok": True,
        "account": credit_info,
        "capacity": capacity,
        "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


async def run_batch_async(args: argparse.Namespace) -> int:
    """多 Tab 并发执行批量生成/下载任务，提速 2.5~4x，并每完成一条原子刷新 manifest.json。"""
    from playwright.async_api import async_playwright

    t_start = time.monotonic()
    spec_path = Path(args.spec).resolve()
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    project_url = validate_project_url(spec["project"])
    raw_out = Path(spec["out_dir"])
    out_dir = (raw_out if raw_out.is_absolute() else (spec_path.parent / raw_out)).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    model = normalize_model(spec.get("model", "Nano Banana 3"))
    ratio = normalize_ratio(spec.get("ratio", "21:9"))
    tier = normalize_download_tier(args.tier or spec.get("tier", "4K"))
    thinking = normalize_thinking(args.thinking or spec.get("thinking", "Medium"))
    concurrency = max(1, min(int(args.concurrency), 4))
    items = preflight_batch_spec(spec, out_dir)
    manifest_path = out_dir / "manifest.json"
    headless = not args.headed

    claimed_ids: set[str] = {it["existing_media_id"] for it in items if it["existing_media_id"]}
    claim_lock = asyncio.Lock()
    manifest_lock = asyncio.Lock()
    results_map: dict[int, dict[str, Any]] = {}

    async with async_playwright() as p:
        ctx = await open_flow_context_async(p, headless=headless)
        try:
            # 1. 主 Tab 登录并一次性配置项目全局默认参数（仅需 1 次，所有并发 Tab 共享！）
            setup_page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            await ensure_logged_in_async(setup_page, project_url)
            await configure_image_defaults_async(
                setup_page,
                model=model,
                ratio=ratio,
                outputs=1,
                gen_resolution="2k",
                thinking=thinking,
            )

            sem = asyncio.Semaphore(concurrency)

            async def worker(idx: int, item: dict[str, Any]) -> None:
                async with sem:
                    # 轻微错峰（0.8s * slot）防止同一毫秒并发提交触发服务端限流
                    if idx > 0:
                        await asyncio.sleep(min(2.4, 0.8 * (idx % concurrency)))
                    page = setup_page if idx == 0 else await ctx.new_page()
                    try:
                        if idx > 0:
                            await ensure_logged_in_async(page, project_url)
                        log.info("=== [%d/%d] 并发执行 %s (%s) ===", idx + 1, len(items), item["id"], item["title"])
                        media_id = item["existing_media_id"]
                        if not media_id:
                            media_id = await generate_single_image_async(
                                page,
                                prompt=item["prompt"],
                                ratio=ratio,
                                claimed_ids=claimed_ids,
                                claim_lock=claim_lock,
                                timeout_s=args.timeout,
                            )

                        item_tier = normalize_download_tier(args.tier or item["tier"])
                        insp = await download_media_by_id_async(
                            page,
                            media_id=media_id,
                            dest_path=item["dest"],
                            tier=item_tier,
                            expected_ratio=ratio,
                            strict_aspect=not args.allow_any_ratio,
                        )

                        extra_downloads: dict[str, Any] = {}
                        for extra in item["extras"]:
                            einsp = await download_media_by_id_async(
                                page,
                                media_id=media_id,
                                dest_path=extra["dest"],
                                tier=extra["tier"],
                                expected_ratio=ratio,
                                strict_aspect=not args.allow_any_ratio,
                            )
                            extra_downloads[extra["tier"]] = asdict(einsp)

                        rec = {
                            "id": item["id"],
                            "title": item["title"],
                            "prompt": item["prompt"],
                            "media_id": media_id,
                            "tier": item_tier,
                            "inspection": asdict(insp),
                            "extra_downloads": extra_downloads,
                        }
                        async with manifest_lock:
                            results_map[idx] = rec
                            ordered = [results_map[k] for k in sorted(results_map)]
                            _write_manifest_atomic(
                                manifest_path,
                                {
                                    "project": project_url,
                                    "model": model,
                                    "ratio": ratio,
                                    "tier": tier,
                                    "thinking": thinking,
                                    "concurrency": concurrency,
                                    "elapsed_seconds": round(time.monotonic() - t_start, 2),
                                    "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                                    "count": len(ordered),
                                    "items": ordered,
                                },
                            )
                    finally:
                        if idx > 0:
                            try:
                                await page.close()
                            except Exception:
                                pass

            worker_results = await asyncio.gather(
                *(worker(i, it) for i, it in enumerate(items)),
                return_exceptions=True,
            )
            errors = [r for r in worker_results if isinstance(r, BaseException)]
            if errors:
                raise errors[0]
        finally:
            await ctx.close()

    elapsed = round(time.monotonic() - t_start, 2)
    log.info("并发批量任务全部完成: %d 项，总耗时 %.1fs（并发=%d, headless=%s）", len(items), elapsed, concurrency, headless)
    print(json.dumps({"ok": True, "manifest": str(manifest_path), "count": len(items), "elapsed_seconds": elapsed}, ensure_ascii=False))
    return 0


# ===== CLI Entrypoints =====

def cmd_login(args: argparse.Namespace) -> int:
    ensure_safe_profile_dir(PROFILE_DIR)
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    exe = find_browser_exe()
    url = validate_flow_entry_url(args.url or FLOW_URL)
    cmd = [
        str(exe),
        f"--user-data-dir={PROFILE_DIR}",
        "--no-first-run",
        "--no-default-browser-check",
        "--new-window",
        "--",
        url,
    ]
    proc = subprocess.Popen(cmd)
    print(json.dumps({
        "ok": True,
        "action": "login_launched",
        "pid": proc.pid,
        "browser": str(exe),
        "profile_dir": str(PROFILE_DIR),
        "url": url,
    }, ensure_ascii=False), flush=True)
    if args.wait:
        proc.wait()
    return 0


def cmd_credits(args: argparse.Namespace) -> int:
    project_url = validate_project_url(args.project)
    report = asyncio.run(fetch_credits_report_async(project_url, headless=not args.headed))
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    acc = report["account"]
    print(f"=== Google Flow 实时积分账户 ({acc['tier_name']}) ===")
    print(f"当前余额: {acc['credits']:,} Google Flow credits")
    if acc["reset_local"]:
        print(f"下次刷新: {acc['reset_local']}")
    print("\n[图片模型与超分]")
    for r in report["capacity"]["images"]:
        print(f"  - {r['name']:22s} | 单次: {r['cost_per_item']:2d} 积分 | 可生成: {r['max_count']}")
    print("\n[视频模型与超分]")
    for r in report["capacity"]["videos"]:
        cnt = f"{r['max_count']:,} 条" if isinstance(r["max_count"], int) else str(r["max_count"])
        print(f"  - {r['name']:36s} | 单次: {r['cost_per_item']:2d} 积分 | 可生成: {cnt}")
    return 0


def cmd_generate(args: argparse.Namespace) -> int:
    from playwright.async_api import async_playwright

    async def _run() -> int:
        project_url = validate_project_url(args.project)
        ratio = normalize_ratio(args.ratio)
        tier = normalize_download_tier(args.tier)
        model = normalize_model(args.model)
        thinking = normalize_thinking(args.thinking)
        out_path = Path(args.out).resolve()

        async with async_playwright() as p:
            ctx = await open_flow_context_async(p, headless=not args.headed)
            try:
                page = ctx.pages[0] if ctx.pages else await ctx.new_page()
                await ensure_logged_in_async(page, project_url)
                await configure_image_defaults_async(page, model=model, ratio=ratio, outputs=1, gen_resolution="2k", thinking=thinking)
                media_id = await generate_single_image_async(
                    page, prompt=args.prompt, ratio=ratio, claimed_ids=set(), claim_lock=asyncio.Lock(), timeout_s=args.timeout
                )
                insp = await download_media_by_id_async(page, media_id=media_id, dest_path=out_path, tier=tier, expected_ratio=ratio)
                print(json.dumps({"ok": True, "project": project_url, "media_id": media_id, "tier": tier, "inspection": asdict(insp)}, ensure_ascii=False, indent=2))
                return 0
            finally:
                await ctx.close()

    return asyncio.run(_run())


def cmd_download(args: argparse.Namespace) -> int:
    from playwright.async_api import async_playwright

    async def _run() -> int:
        project_url = validate_project_url(args.project)
        media_id = validate_media_id(args.media_id)
        ratio = normalize_ratio(args.ratio)
        tier = normalize_download_tier(args.tier)
        out_path = Path(args.out).resolve()

        async with async_playwright() as p:
            ctx = await open_flow_context_async(p, headless=not args.headed)
            try:
                page = ctx.pages[0] if ctx.pages else await ctx.new_page()
                await ensure_logged_in_async(page, project_url)
                insp = await download_media_by_id_async(page, media_id=media_id, dest_path=out_path, tier=tier, expected_ratio=ratio)
                print(json.dumps({"ok": True, "project": project_url, "media_id": media_id, "tier": tier, "inspection": asdict(insp)}, ensure_ascii=False, indent=2))
                return 0
            finally:
                await ctx.close()

    return asyncio.run(_run())


def cmd_batch(args: argparse.Namespace) -> int:
    return asyncio.run(run_batch_async(args))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Google Flow 本地高并发自动化与积分核算工具（Nano Banana 3）")
    sub = p.add_subparsers(dest="command", required=True)

    p_login = sub.add_parser("login", help="打开纯净 Chrome 独立 Profile 完成 Google Flow 首次登录")
    p_login.add_argument("--url", default=FLOW_URL)
    p_login.add_argument("--no-wait", dest="wait", action="store_false", default=True)
    p_login.set_defaults(func=cmd_login)

    p_cred = sub.add_parser("credits", help="秒查当前 Google Flow 实时积分余额与图片/视频可生成数量")
    p_cred.add_argument("--project", required=True, help="任意已有的 Flow 项目 URL")
    p_cred.add_argument("--json", action="store_true", help="输出结构化 JSON")
    p_cred.add_argument("--headed", action="store_true", help="显示浏览器窗口（默认静默 headless）")
    p_cred.set_defaults(func=cmd_credits)

    p_gen = sub.add_parser("generate", help="自动提交单张提示词并下载校验真 2K/4K/8K 原图")
    p_gen.add_argument("--project", required=True)
    p_gen.add_argument("--prompt", required=True)
    p_gen.add_argument("--out", required=True)
    p_gen.add_argument("--model", default="Nano Banana 3")
    p_gen.add_argument("--ratio", default="21:9")
    p_gen.add_argument("--tier", default="2K", help="下载清晰度：2K（极速~5s）/ 4K / 8K")
    p_gen.add_argument("--thinking", default="Medium", help="Low / Medium（推荐提速）/ High")
    p_gen.add_argument("--timeout", type=int, default=180)
    p_gen.add_argument("--headed", action="store_true", help="显示浏览器窗口（默认静默 headless）")
    p_gen.set_defaults(func=cmd_generate)

    p_dl = sub.add_parser("download", help="按 media_id 直接下载并校验真 2K/4K/8K 原图")
    p_dl.add_argument("--project", required=True)
    p_dl.add_argument("--media-id", required=True)
    p_dl.add_argument("--out", required=True)
    p_dl.add_argument("--ratio", default="21:9")
    p_dl.add_argument("--tier", default="4K")
    p_dl.add_argument("--headed", action="store_true")
    p_dl.set_defaults(func=cmd_download)

    p_batch = sub.add_parser("batch", help="多 Tab 并发执行批量生成/下载并输出 manifest.json")
    p_batch.add_argument("--spec", required=True)
    p_batch.add_argument("--concurrency", type=int, default=3, help="并发 Tab 数（1~4，默认 3）")
    p_batch.add_argument("--tier", default=None, help="覆盖 spec 中的默认下载清晰度（如 2K / 4K）")
    p_batch.add_argument("--thinking", default=None, help="覆盖 spec 中的思考深度（Low / Medium / High）")
    p_batch.add_argument("--allow-any-ratio", action="store_true", help="允许 Agent 遵循提示词内自定义比例（仍强制校验长边分辨率）")
    p_batch.add_argument("--timeout", type=int, default=180)
    p_batch.add_argument("--headed", action="store_true", help="显示浏览器窗口（默认静默 headless）")
    p_batch.set_defaults(func=cmd_batch)
    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
