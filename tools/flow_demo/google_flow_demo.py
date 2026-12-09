"""Google Flow 本地持久化登录态自动化工具（基于 flow-channel 协议适配新版 Flow + Nano Banana 3）。

核心架构：
1. 登录态物理隔离在 ~/.google_flow_submit/profile（严禁落入任何 Git 仓库）；
2. `login` 使用本机纯净原生 Chrome 启动独立 Profile，规避 Google 账号登录风控；
3. `generate` / `download` / `batch` 通过 Playwright 持久化上下文驱动新版 Flow UI：
   - 自动配置 Agent settings -> Image defaults（Nano Banana 3 / 全 14 档比例含 21:9 / x1 / 2k / Thinking level）；
   - 提交前后 data-media-id 集合差量精确认领成品，基于错误基线计数安全重试；
   - 复刻 flow-channel 真 Enter 协议（focus + Enter 触发生成与 2K/4K/8K 原图下载）；
   - 先落盘同目录临时文件完成 PIL 硬校验，全部通过后 os.replace 原子落位，失败零残留。
"""

from __future__ import annotations

import argparse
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
MAX_IMAGE_BYTES = 250 * 1024 * 1024  # 兼容 8K 高码率大图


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
    """仅允许 https://flow.google.com 域下的安全入口，严防参数注入或跳转外部源。"""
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
    """新版 Flow 右侧为 Creative Agent 对话框，确保提示词带明确出图指令与目标画幅。"""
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
    """根据图像真实解码格式规范输出扩展名，避免 JPEG 字节落盘为 .png 导致格式与后缀不一致。"""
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
    """对已解码的 PIL 图像计算 4-邻域拉普拉斯方差（长边限 2048 保持可比性与低内存）。"""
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
    """校验下载落盘图片：非空、合法图像、长边达标、相对宽高比误差 <= 6%。"""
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
) -> ImageInspection:
    """对暂存下载文件执行全量解码与硬门禁校验，全部通过后原子替换至目标路径；失败自动清理暂存文件。"""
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
        if not insp.passed_aspect:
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
    """根据聊天流内错误文案计数变化决策状态：返回 (action, new_baseline, new_retries)。
    action 取值: 'none' | 'retry' | 'fail'
    """
    if current_err_count <= baseline_err_count:
        return "none", baseline_err_count, retries_used
    if retries_used < max_retries:
        return "retry", current_err_count, retries_used + 1
    return "fail", current_err_count, retries_used


def find_browser_exe() -> Path:
    for cand in CHROME_CANDIDATES:
        if cand.is_file():
            return cand
    raise FileNotFoundError("未找到本机安装的 Chrome 或 Edge 浏览器。")


def open_flow_context(playwright_inst: Any, headless: bool = False):
    ensure_safe_profile_dir(PROFILE_DIR)
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    exe = find_browser_exe()
    channel = "msedge" if "msedge" in exe.name.lower() else "chrome"
    try:
        return playwright_inst.chromium.launch_persistent_context(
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


def ensure_logged_in(page: Any, project_url: str, timeout_s: int = 45, max_nav_retries: int = 3) -> None:
    last_err: Exception | None = None
    for attempt in range(1, max_nav_retries + 1):
        try:
            page.goto(project_url, wait_until="domcontentloaded", timeout=45_000)
            last_err = None
            break
        except Exception as exc:
            last_err = exc
            log.warning("第 %d/%d 次导航 Flow 失败 (%s)，稍后重试...", attempt, max_nav_retries, exc)
            time.sleep(3.0 * attempt)
    if last_err is not None:
        raise last_err

    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if "accounts.google.com" in page.url:
            raise RuntimeError("Google Flow 登录态已失效，请重新运行 login_flow.bat 完成登录。")
        if page.locator("button[aria-label='Agent settings']").count() > 0:
            time.sleep(1.0)
            return
        time.sleep(0.5)
    raise TimeoutError(f"等待 Flow 项目工作台就绪超时（当前 URL: {page.url}）。")


def configure_image_defaults(
    page: Any,
    model: str = "Nano Banana 3",
    ratio: str = "21:9",
    outputs: int = 1,
    gen_resolution: str = "2k",
    thinking: str = "High",
) -> None:
    """确定性配置右侧 flow-agent-panel 内的 Agent settings -> Image defaults 面板。"""
    model = normalize_model(model)
    ratio = normalize_ratio(ratio)
    thinking = normalize_thinking(thinking)
    if outputs not in (1, 2, 3, 4):
        raise ValueError("outputs 必须为 1~4。")
    gen_res_label = gen_resolution.strip().lower()
    if gen_res_label not in ("1k", "2k"):
        raise ValueError("生成阶段 resolution 仅支持 1k 或 2k（4K/8K 在下载菜单触发）。")

    agent_panel = page.locator("flow-agent-panel")
    agent_panel.locator("button[aria-label='Agent settings']").first.click()
    time.sleep(0.7)
    agent_panel.get_by_text("Image defaults", exact=False).first.click()
    time.sleep(0.7)

    # 1. Model（限定在 flow-agent-panel 作用域内避免误点历史对话文案）
    agent_panel.get_by_text(model, exact=False).first.click()
    time.sleep(0.35)

    # 2. Aspect ratio
    ar_btn = agent_panel.locator("button[aria-label^='Aspect ratio']").first
    ar_label = ar_btn.get_attribute("aria-label") or ""
    if ratio not in ar_label:
        ar_btn.click()
        time.sleep(0.5)
        opt = page.locator("[role='menuitemradio']", has_text=re.compile(rf"^{re.escape(ratio)}\b")).first
        if opt.count() == 0:
            raise RuntimeError(f"Flow 比例菜单中未找到 {ratio}")
        opt.click()
        time.sleep(0.45)

    # 3. Outputs / Resolution / Thinking level
    panel_buttons = agent_panel.locator("button")
    panel_buttons.filter(has_text=re.compile(rf"^x{outputs}$", re.IGNORECASE)).first.click()
    time.sleep(0.25)
    panel_buttons.filter(has_text=re.compile(rf"^{gen_res_label}$", re.IGNORECASE)).first.click()
    time.sleep(0.25)
    panel_buttons.filter(has_text=re.compile(rf"^{thinking}$", re.IGNORECASE)).first.click()
    time.sleep(0.25)

    # Verify ratio updated
    final_ar = ar_btn.get_attribute("aria-label") or ""
    if ratio not in final_ar:
        raise RuntimeError(f"Flow 未确认比例 {ratio}（当前显示: {final_ar!r}）")

    # Close Image defaults -> Agent settings
    for _ in range(2):
        back = agent_panel.locator("button[aria-label='Back']").first
        if back.count() > 0:
            back.click()
            time.sleep(0.4)

    log.info("已确认 Flow 默认参数: model=%s, ratio=%s, x%d, %s, thinking=%s", model, ratio, outputs, gen_res_label, thinking)


def list_media_ids(page: Any) -> list[str]:
    return page.evaluate(
        """() => [...document.querySelectorAll('img[data-media-id]')].map(img => img.getAttribute('data-media-id')).filter(Boolean)"""
    )


def _count_chat_errors(page: Any) -> int:
    return int(
        page.evaluate(
            """() => {
                const txt = document.querySelector('flow-chat-scroller')?.innerText || '';
                const matches = txt.match(/Something went wrong/gi);
                return matches ? matches.length : 0;
            }"""
        )
    )


def generate_single_image(
    page: Any,
    prompt: str,
    ratio: str = "21:9",
    timeout_s: int = 180,
) -> str:
    """提交单次出图并返回新生成的 data-media-id。"""
    before_ids = set(list_media_ids(page))
    baseline_err_count = _count_chat_errors(page)
    retries_used = 0
    full_prompt = build_agent_prompt(prompt, ratio)

    editor = page.locator("flow-base-prompt-box [role='textbox'], [contenteditable='true'][role='textbox']").first
    editor.wait_for(state="visible", timeout=15_000)
    editor.click()
    time.sleep(0.25)
    page.keyboard.press("Control+A")
    page.keyboard.press("Backspace")
    time.sleep(0.15)
    page.keyboard.insert_text(full_prompt)
    time.sleep(0.4)

    gen_btn = page.locator("button[aria-label='Start generation']").first
    gen_btn.wait_for(state="visible", timeout=10_000)
    if gen_btn.is_disabled():
        raise RuntimeError("Start generation 按钮处于禁用状态，请检查提示词输入或账户额度。")
    gen_btn.focus()
    time.sleep(0.2)
    # 遵循 flow-channel 协议：聚焦后发真实 Enter 键触发生成
    page.keyboard.press("Enter")
    log.info("已通过真实 Enter 提交生成任务，等待新成品格子...")

    deadline = time.time() + timeout_s
    while time.time() < deadline:
        time.sleep(3.0)
        snap = page.evaluate(
            """(before) => {
                const bset = new Set(before);
                const imgs = [...document.querySelectorAll('img[data-media-id]')].map(img => ({
                    id: img.getAttribute('data-media-id'),
                    nw: img.naturalWidth,
                    nh: img.naturalHeight,
                    complete: img.complete
                })).filter(x => x.id && !bset.has(x.id));
                const txt = document.querySelector('flow-chat-scroller')?.innerText || '';
                const matches = txt.match(/Something went wrong/gi);
                return { imgs, errCount: matches ? matches.length : 0, chatTail: txt.slice(-240) };
            }""",
            list(before_ids),
        )
        ready = [x for x in snap["imgs"] if x["complete"] and x["nw"] > 200]
        if ready:
            media_id = validate_media_id(ready[0]["id"])
            log.info("新成品就绪: media_id=%s (网格预览 %dx%d)", media_id, ready[0]["nw"], ready[0]["nh"])
            return media_id

        action, baseline_err_count, retries_used = evaluate_chat_error_retry(
            baseline_err_count, int(snap["errCount"]), retries_used, max_retries=1
        )
        if action == "retry":
            try_btn = page.locator("flow-agent-panel button:has-text('Try again')").last
            if try_btn.count() > 0:
                log.warning("检测到 Flow 新增瞬时报错（计数=%d），自动点击 Try again 重试...", baseline_err_count)
                try_btn.click()
                time.sleep(2.0)
                continue
            raise RuntimeError(f"Flow 生成返回错误且无重试按钮: {snap['chatTail'][-160:]}")
        if action == "fail":
            raise RuntimeError(f"Flow 生成重试后仍报错: {snap['chatTail'][-160:]}")

    raise TimeoutError(f"等待 Flow 出图超时（>{timeout_s}s）。")


def download_media_by_id(
    page: Any,
    media_id: str,
    dest_path: Path,
    tier: str = "4K",
    expected_ratio: str = "21:9",
) -> ImageInspection:
    """按 flow-channel 协议通过 More options -> Download -> 2K/4K/8K (focus + Enter) 原子下载并做硬校验。"""
    media_id = validate_media_id(media_id)
    tier = normalize_download_tier(tier)
    tier_cfg = DOWNLOAD_TIERS[tier]
    dest_path.parent.mkdir(parents=True, exist_ok=True)

    page.keyboard.press("Escape")
    time.sleep(0.3)

    tile = page.locator(f"flow-grid-tile-container:has([data-media-id='{media_id}'])").first
    tile.wait_for(state="visible", timeout=20_000)
    tile.scroll_into_view_if_needed()

    dl_trigger = page.locator(
        ".cdk-overlay-pane [role='menuitem']",
        has_text=re.compile(r"Download|下载|下載", re.IGNORECASE),
    ).first

    opened = False
    for attempt in range(1, 4):
        try:
            tile.hover()
            time.sleep(0.6)
            more_btn = tile.locator("button[aria-label='More options'], button:has-text('more_vert')").first
            more_btn.wait_for(state="visible", timeout=8_000)
            more_btn.click(force=(attempt > 1))
            time.sleep(0.6)
            if dl_trigger.count() > 0 and dl_trigger.is_visible():
                opened = True
                break
        except Exception as exc:
            log.warning("第 %d 次展开 More options 菜单异常: %s", attempt, exc)
        page.keyboard.press("Escape")
        time.sleep(0.4)
    if not opened:
        raise RuntimeError(f"无法为 media_id={media_id} 展开 More options 下载菜单。")

    dl_trigger.hover()
    time.sleep(0.5)
    try:
        dl_trigger.click()
    except Exception:
        pass
    time.sleep(0.6)

    tier_item = page.locator(
        ".cdk-overlay-pane [role='menuitem'], .cdk-overlay-pane button",
        has_text=re.compile(rf"^{re.escape(tier_cfg['menu_match'])}\b", re.IGNORECASE),
    ).last
    tier_item.wait_for(state="visible", timeout=12_000)
    disabled = tier_item.is_disabled() or (tier_item.get_attribute("aria-disabled") == "true")
    if disabled:
        raise RuntimeError(f"下载选项 {tier} 当前不可用（disabled）。")

    log.info("开始触发 %s 真原图下载（focus + 真实 Enter），media_id=%s ...", tier, media_id)
    with page.expect_download(timeout=tier_cfg["timeout_ms"]) as dl_info:
        tier_item.focus()
        time.sleep(0.2)
        page.keyboard.press("Enter")
    download = dl_info.value

    dl_err = download.failure()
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
        download.save_as(str(staging_path))
        page.keyboard.press("Escape")
        time.sleep(0.25)
        insp = finalize_staged_download(
            staging_path=staging_path,
            dest_path=dest_path,
            expected_tier=tier,
            expected_ratio=expected_ratio,
        )
    except Exception:
        staging_path.unlink(missing_ok=True)
        raise

    log.info(
        "下载并校验完成: %s -> %dx%d (%s, %.2f MB, AR=%.3f, Laplacian=%.1f)",
        Path(insp.path).name,
        insp.width,
        insp.height,
        insp.format,
        insp.file_bytes / (1024 * 1024),
        insp.aspect_ratio,
        insp.sharpness_laplacian,
    )
    return insp


def _write_manifest_atomic(manifest_path: Path, payload: dict[str, Any]) -> None:
    tmp_fd, tmp_name = tempfile.mkstemp(prefix=".manifest_", suffix=".json", dir=str(manifest_path.parent))
    os.close(tmp_fd)
    tmp_path = Path(tmp_name)
    try:
        tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp_path, manifest_path)
    finally:
        tmp_path.unlink(missing_ok=True)


# ===== CLI Commands =====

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


def cmd_generate(args: argparse.Namespace) -> int:
    from playwright.sync_api import sync_playwright

    project_url = validate_project_url(args.project)
    ratio = normalize_ratio(args.ratio)
    tier = normalize_download_tier(args.tier)
    model = normalize_model(args.model)
    thinking = normalize_thinking(args.thinking)
    out_path = Path(args.out).resolve()

    with sync_playwright() as p:
        ctx = open_flow_context(p, headless=args.headless)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            ensure_logged_in(page, project_url)
            configure_image_defaults(page, model=model, ratio=ratio, outputs=1, gen_resolution="2k", thinking=thinking)
            media_id = generate_single_image(page, prompt=args.prompt, ratio=ratio, timeout_s=args.timeout)
            insp = download_media_by_id(page, media_id=media_id, dest_path=out_path, tier=tier, expected_ratio=ratio)
            result = {"ok": True, "project": project_url, "media_id": media_id, "tier": tier, "inspection": asdict(insp)}
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        finally:
            ctx.close()


def cmd_download(args: argparse.Namespace) -> int:
    from playwright.sync_api import sync_playwright

    project_url = validate_project_url(args.project)
    media_id = validate_media_id(args.media_id)
    ratio = normalize_ratio(args.ratio)
    tier = normalize_download_tier(args.tier)
    out_path = Path(args.out).resolve()

    with sync_playwright() as p:
        ctx = open_flow_context(p, headless=args.headless)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            ensure_logged_in(page, project_url)
            insp = download_media_by_id(page, media_id=media_id, dest_path=out_path, tier=tier, expected_ratio=ratio)
            result = {"ok": True, "project": project_url, "media_id": media_id, "tier": tier, "inspection": asdict(insp)}
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        finally:
            ctx.close()


def preflight_batch_spec(spec: dict[str, Any], out_dir: Path) -> list[dict[str, Any]]:
    """启动浏览器前全量校验 batch 规格，拦截路径穿越、重复输出路径与缺字段问题。"""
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


def cmd_batch(args: argparse.Namespace) -> int:
    """按 JSON 规格批量执行生成/下载并每完成一条原子刷新 manifest.json。"""
    from playwright.sync_api import sync_playwright

    spec_path = Path(args.spec).resolve()
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    project_url = validate_project_url(spec["project"])
    raw_out = Path(spec["out_dir"])
    out_dir = (raw_out if raw_out.is_absolute() else (spec_path.parent / raw_out)).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    model = normalize_model(spec.get("model", "Nano Banana 3"))
    ratio = normalize_ratio(spec.get("ratio", "21:9"))
    tier = normalize_download_tier(spec.get("tier", "4K"))
    thinking = normalize_thinking(spec.get("thinking", "High"))
    items = preflight_batch_spec(spec, out_dir)
    manifest_path = out_dir / "manifest.json"

    records: list[dict[str, Any]] = []
    with sync_playwright() as p:
        ctx = open_flow_context(p, headless=args.headless)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            ensure_logged_in(page, project_url)
            configure_image_defaults(page, model=model, ratio=ratio, outputs=1, gen_resolution="2k", thinking=thinking)

            for idx, item in enumerate(items, 1):
                log.info("=== [%d/%d] %s (%s) ===", idx, len(items), item["id"], item["title"])
                media_id = item["existing_media_id"]
                if not media_id:
                    media_id = generate_single_image(page, prompt=item["prompt"], ratio=ratio, timeout_s=args.timeout)

                insp = download_media_by_id(
                    page,
                    media_id=media_id,
                    dest_path=item["dest"],
                    tier=item["tier"],
                    expected_ratio=ratio,
                )

                extra_downloads: dict[str, Any] = {}
                for extra in item["extras"]:
                    einsp = download_media_by_id(
                        page,
                        media_id=media_id,
                        dest_path=extra["dest"],
                        tier=extra["tier"],
                        expected_ratio=ratio,
                    )
                    extra_downloads[extra["tier"]] = asdict(einsp)

                records.append({
                    "id": item["id"],
                    "title": item["title"],
                    "prompt": item["prompt"],
                    "media_id": media_id,
                    "tier": item["tier"],
                    "inspection": asdict(insp),
                    "extra_downloads": extra_downloads,
                })
                _write_manifest_atomic(
                    manifest_path,
                    {
                        "project": project_url,
                        "model": model,
                        "ratio": ratio,
                        "tier": tier,
                        "thinking": thinking,
                        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "count": len(records),
                        "items": records,
                    },
                )
        finally:
            ctx.close()

    log.info("批量任务全部完成，清单已写入: %s", manifest_path)
    print(json.dumps({"ok": True, "manifest": str(manifest_path), "count": len(records)}, ensure_ascii=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Google Flow 本地持久化自动化工具（Nano Banana 3）")
    sub = p.add_subparsers(dest="command", required=True)

    p_login = sub.add_parser("login", help="打开纯净 Chrome 独立 Profile 完成 Google Flow 首次登录")
    p_login.add_argument("--url", default=FLOW_URL)
    p_login.add_argument("--no-wait", dest="wait", action="store_false", default=True)
    p_login.set_defaults(func=cmd_login)

    p_gen = sub.add_parser("generate", help="自动提交单张提示词并下载校验真 2K/4K/8K 原图")
    p_gen.add_argument("--project", required=True, help="Flow 项目 URL")
    p_gen.add_argument("--prompt", required=True, help="英文/中文生图提示词")
    p_gen.add_argument("--out", required=True, help="输出文件路径")
    p_gen.add_argument("--model", default="Nano Banana 3")
    p_gen.add_argument("--ratio", default="21:9")
    p_gen.add_argument("--tier", default="4K", help="下载清晰度：2K / 4K / 8K")
    p_gen.add_argument("--thinking", default="High", help="Low / Medium / High")
    p_gen.add_argument("--timeout", type=int, default=180)
    p_gen.add_argument("--headless", action="store_true")
    p_gen.set_defaults(func=cmd_generate)

    p_dl = sub.add_parser("download", help="按 media_id 直接从项目下载并校验真 2K/4K/8K 原图")
    p_dl.add_argument("--project", required=True)
    p_dl.add_argument("--media-id", required=True)
    p_dl.add_argument("--out", required=True)
    p_dl.add_argument("--ratio", default="21:9")
    p_dl.add_argument("--tier", default="4K")
    p_dl.add_argument("--headless", action="store_true")
    p_dl.set_defaults(func=cmd_download)

    p_batch = sub.add_parser("batch", help="按 JSON 规格批量生成/下载并输出 manifest.json")
    p_batch.add_argument("--spec", required=True)
    p_batch.add_argument("--timeout", type=int, default=180)
    p_batch.add_argument("--headless", action="store_true")
    p_batch.set_defaults(func=cmd_batch)
    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
