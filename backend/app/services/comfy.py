# -*- coding: utf-8 -*-
"""ComfyUI 客户端：只走官方 HTTP / WebSocket API，不再 subprocess 调外部脚本。

支持 mock 模式（GACHA_COMFY_MOCK=1）：不连 ComfyUI，用本地占位图跑通全链路，
便于离线冒烟与前端联调。
"""
from __future__ import annotations

import io
import json
import time
import uuid
from collections.abc import Callable
from typing import Any

import httpx

from ..config import get_settings
from ..core.workflow import WorkflowRegistry, WorkflowSpec


class ComfyError(Exception):
    """ComfyUI 侧失败（网络、执行错误、超时）。"""


class ComfyExecutionError(ComfyError):
    """确定性的节点执行错误、模型错配或请求被拒（HTTP 4xx），重试必败，不自动重试。"""


class CancelledError(Exception):
    """任务被用户取消。"""


def _model_basename(name: str) -> str:
    return str(name or "").strip().replace("\\", "/").rsplit("/", 1)[-1].lower()


def _friendly_exec_hint(msg: str) -> str:
    low = msg.lower()
    if "clip input is invalid: none" in low or "does not contain a valid clip" in low:
        return "（当前底模是纯 UNet 权重、不含内置 CLIP 编码器；请将工作流切换为 anima.json / moss.json，或改选完整 SDXL 底模）"
    if "could not detect model type" in low:
        return "（加载器无法识别该权重结构；请检查工作流与底模类型 SDXL vs UNet 是否匹配）"
    return ""


def format_comfy_status_error(status_obj: dict[str, Any] | None) -> str:
    """从 ComfyUI /history 的 status 对象中精准提炼 execution_error，避免被前置事件挤出截断窗口。"""
    if not isinstance(status_obj, dict):
        return "ComfyUI 执行失败（未知状态）"
    for item in reversed(status_obj.get("messages") or []):
        if (isinstance(item, (list, tuple)) and len(item) >= 2
                and item[0] == "execution_error" and isinstance(item[1], dict)):
            err = item[1]
            ntype = str(err.get("node_type") or "未知节点").strip()
            nid = str(err.get("node_id") or "?").strip()
            raw_msg = " ".join(str(err.get("exception_message") or "执行异常").split())
            hint = _friendly_exec_hint(raw_msg)
            return f"ComfyUI 节点 {ntype}(#{nid}) 失败: {raw_msg}{hint}"[:480]
    return ("ComfyUI 执行失败: " + json.dumps(status_obj, ensure_ascii=False))[:480]


def format_comfy_prompt_error(status_code: int, raw_text: str) -> str:
    """提炼 ComfyUI POST /prompt 返回的 4xx node_errors，给出可读中文诊断。"""
    try:
        data = json.loads(raw_text or "{}")
    except Exception:
        return f"ComfyUI 拒绝任务 ({status_code}): {(raw_text or '')[:360]}"
    if not isinstance(data, dict):
        return f"ComfyUI 拒绝任务 ({status_code}): {str(data)[:360]}"
    err = data.get("error") if isinstance(data.get("error"), dict) else {}
    top_msg = str(err.get("message") or "工作流参数校验未通过").strip()
    details: list[str] = []
    node_errors = data.get("node_errors")
    if isinstance(node_errors, dict):
        for nid, ninfo in list(node_errors.items())[:3]:
            if not isinstance(ninfo, dict):
                continue
            ctype = ninfo.get("class_type") or f"#{nid}"
            for e in (ninfo.get("errors") or [])[:2]:
                if isinstance(e, dict):
                    emsg = str(e.get("details") or e.get("message") or "").strip()
                    if emsg:
                        details.append(f"{ctype}: {emsg}")
    tail = f"（{'；'.join(details)}）" if details else ""
    return f"ComfyUI 拒绝任务 ({status_code}): {top_msg}{tail}"[:480]


class ComfyClient:
    def __init__(self, settings=None, client_id: str | None = None):
        self.s = settings or get_settings()
        self.client_id = client_id or f"gacha-{uuid.uuid4().hex[:12]}"
        self.http = httpx.Client(base_url=self.s.comfy_url, timeout=10.0)
        self.workflows = WorkflowRegistry(self.s.workflow_dir)

    # ---------- 基础 ----------
    def status(self) -> dict:
        if self.s.comfy_mock:
            return {"online": True, "mock": True, "url": self.s.comfy_url,
                    "message": "mock 模式：不会连接 ComfyUI，生图返回占位图"}
        try:
            r = self.http.get("/system_stats", timeout=3.0)
            r.raise_for_status()
            return {"online": True, "mock": False, "url": self.s.comfy_url,
                    "system": r.json().get("system", {})}
        except Exception as exc:
            return {"online": False, "mock": False, "url": self.s.comfy_url,
                    "message": f"无法连接 ComfyUI: {exc}"}

    def object_info(self, node: str) -> dict:
        if self.s.comfy_mock:
            return {}
        r = self.http.get(f"/object_info/{node}", timeout=8.0)
        r.raise_for_status()
        return r.json().get(node, {})

    def _enum(self, node: str, key: str, index: int = 0) -> list[str]:
        try:
            info = self.object_info(node)
            required = info.get("input", {}).get("required", {})
            val = required.get(key)
            if isinstance(val, list) and val and isinstance(val[index], list):
                return sorted(str(x) for x in val[index])
        except Exception:
            pass
        return []

    def checkpoints(self) -> list[str]:
        return self._enum("CheckpointLoaderSimple", "ckpt_name")

    # 纯 UNet 权重（Anima / MOSS / Flux）在 ComfyUI 里属于另一套枚举：UNETLoader
    # 只扫 models/unet 与 models/diffusion_models。两者不是同一批文件，前端必须
    # 按 workflow 分开列，否则「checkpoint」下拉里永远看不到 MOSS。
    def unets(self) -> list[str]:
        return self._enum("UNETLoader", "unet_name")

    def loras(self) -> list[str]:
        return self._enum("LoraLoader", "lora_name")

    def samplers(self) -> list[str]:
        return self._enum("KSampler", "sampler_name")

    def schedulers(self) -> list[str]:
        return self._enum("KSampler", "scheduler")

    # Anima / Qwen 分支要单独填 CLIP 与 VAE 文件名，手写极易打错（少个下划线就
    # 报 node_errors），所以和 checkpoint / LoRA 一样从 /object_info 枚举出来喂补全。
    def vaes(self) -> list[str]:
        return self._enum("VAELoader", "vae_name")

    def clips(self) -> list[str]:
        return self._enum("CLIPLoader", "clip_name")

    def models(self) -> dict:
        if self.s.comfy_mock:
            return {"checkpoints": ["waiIllustriousSDXL_v170.safetensors"], "unet": [],
                    "loras": [], "samplers": ["euler_ancestral", "euler", "dpmpp_2m"],
                    "schedulers": ["normal", "karras"], "vae": [], "clip": [], "mock": True}
        unets = self.unets()
        unet_bases = {_model_basename(u) for u in unets if u}
        # link_unet_models.py 会把误放在 checkpoints/ 下的纯 UNet 硬链接到 diffusion_models/；
        # 这里从 checkpoints 候选中剔除已归属纯 UNet 的同名权重，防止 SDXL 工作流误选导致 CLIP=None。
        ckpts = [c for c in self.checkpoints() if _model_basename(c) not in unet_bases]
        return {"checkpoints": ckpts, "unet": unets,
                "loras": self.loras(), "samplers": self.samplers(),
                "schedulers": self.schedulers(), "vae": self.vaes(),
                "clip": self.clips(), "mock": False}

    def validate_model_compat(self, *, profile: dict, workflow_name: str,
                              unets: list[str] | None = None,
                              raw_checkpoints: list[str] | None = None) -> None:
        """提交前校验「工作流加载器类型 ↔ 底模权重类型」是否匹配，错配时立即抛不可重试诊断。"""
        if self.s.comfy_mock and unets is None and raw_checkpoints is None:
            return
        ckpt = str((profile or {}).get("checkpoint") or "").strip()
        if not ckpt:
            return
        kind = self.workflows.ckpt_kind(workflow_name)
        if kind not in ("checkpoint", "unet"):
            return
        unet_list = self.unets() if unets is None else unets
        ckpt_list = self.checkpoints() if raw_checkpoints is None else raw_checkpoints
        if not unet_list and not ckpt_list:
            return
        base = _model_basename(ckpt)
        unet_bases = {_model_basename(u) for u in unet_list if u}
        ckpt_bases = {_model_basename(c) for c in ckpt_list if c}
        if kind == "checkpoint" and base in unet_bases:
            raise ComfyExecutionError(
                f"模型与工作流不匹配：「{ckpt}」是纯 UNet 权重（不含内置 CLIP/VAE），"
                f"不能用 {workflow_name}（SDXL 加载器）运行；请切换为 anima.json / moss.json 工作流或改选完整 SDXL 底模"
            )
        if kind == "unet" and unet_bases and base not in unet_bases and base in ckpt_bases:
            raise ComfyExecutionError(
                f"模型与工作流不匹配：「{ckpt}」是完整 SDXL 底模，"
                f"不能用 {workflow_name}（UNETLoader）运行；请将工作流切换为 sdxl_minimal.json 或改选纯 UNet 模型"
            )

    # ---------- workflow ----------
    def build_workflow(self, *, profile: dict, prompt: str, negative: str,
                       seed: int, workflow_name: str = "sdxl_minimal.json",
                       prefix: str = "gacha", spec: WorkflowSpec | None = None) -> dict:
        """读模板 → 按 spec 渲染占位符 → 按 spec 注入 LoRA。

        节点 ID、占位符集合、LoRA 槽位全部由 spec 数据驱动；spec=None 时按文件名现读，
        没有 spec 文件的老模板自动降级到 SDXL 兼容模式（老预设无需改一个字）。
        """
        spec = spec or self.workflows.load(workflow_name)
        path = self.s.workflow_dir / spec.template
        if not path.is_file():
            raise ComfyError(f"workflow 模板不存在: {path}")
        template = json.loads(path.read_text(encoding="utf-8"))
        wf = {k: v for k, v in template.items() if not k.startswith("_")}

        # LoRA 链起点从 spec 的 MODEL_SRC/CLIP_SRC 默认值读，不再写死 "1"。
        defaults = spec.params.get("MODEL_SRC", {}).get("default", "1")
        clip_defaults = spec.params.get("CLIP_SRC", {}).get("default", "1")
        model_src, clip_src = str(defaults), str(clip_defaults)
        lora_cfg = spec.lora
        for i, lora in enumerate(profile.get("loras") or []):
            name = str(lora.get("name") or "").strip()
            if not name:
                continue
            if not lora_cfg:
                raise ComfyError(f"workflow {spec.id} 不支持 LoRA")
            weight = float(lora.get("weight", 1.0))
            nid = str(int(lora_cfg.get("node_prefix", 100)) + i)
            node = spec.lora_node(nid, name, weight, model_src, clip_src)
            if node:
                wf[nid] = node
                model_src, clip_src = nid, nid

        params = spec.resolve_params(profile=profile, prompt=prompt, negative=negative,
                                     seed=seed, prefix=prefix,
                                     model_src=model_src, clip_src=clip_src)
        for node in wf.values():
            inputs = node.get("inputs", {})
            for key, val in list(inputs.items()):
                inputs[key] = self._resolve(val, params)
        return wf

    @staticmethod
    def _resolve(val: Any, params: dict) -> Any:
        if isinstance(val, str) and val.startswith("$"):
            key = val[1:]
            if key not in params:
                raise ComfyError(f"workflow 占位符无对应参数: {val}")
            return params[key]
        if isinstance(val, list):
            return [ComfyClient._resolve(v, params) for v in val]
        return val

    # ---------- 提交 / 取结果 ----------
    def submit(self, workflow: dict) -> str:
        if self.s.comfy_mock:
            return f"mock-{uuid.uuid4().hex[:12]}"
        r = self.http.post("/prompt", json={"prompt": workflow,
                                            "client_id": self.client_id}, timeout=20.0)
        if r.status_code >= 400:
            msg = format_comfy_prompt_error(r.status_code, r.text)
            if 400 <= r.status_code < 500:
                raise ComfyExecutionError(msg)
            raise ComfyError(msg)
        data = r.json()
        pid = data.get("prompt_id")
        if not pid:
            raise ComfyError(f"ComfyUI 未返回 prompt_id: {str(data)[:300]}")
        return pid

    def history(self, prompt_id: str) -> dict | None:
        r = self.http.get(f"/history/{prompt_id}", timeout=8.0)
        r.raise_for_status()
        return r.json().get(prompt_id)

    def _images_from_history(self, record: dict, result_nodes: tuple[str, ...] = ()) -> list[dict]:
        """取结果图。spec 声明了 result_nodes 就只认这些节点——多 workflow 里
        中间预览节点也会产 images[]，全扫会把预览当成品收进来。空 tuple = 老行为。"""
        out = []
        allowed = set(result_nodes) if result_nodes else None
        for nid, node in (record.get("outputs") or {}).items():
            if allowed is not None and str(nid) not in allowed:
                continue
            for img in node.get("images", []) or []:
                out.append({"filename": img.get("filename", ""),
                            "subfolder": img.get("subfolder", ""),
                            "type": img.get("type", "output")})
        return out

    def view(self, info: dict) -> bytes:
        r = self.http.get("/view", params={"filename": info["filename"],
                                           "subfolder": info.get("subfolder", ""),
                                           "type": info.get("type", "output")},
                          timeout=30.0)
        r.raise_for_status()
        return r.content

    def interrupt(self) -> None:
        if self.s.comfy_mock:
            return
        try:
            self.http.post("/interrupt", timeout=5.0)
        except Exception:
            pass

    def wait_result(self, prompt_id: str, *, on_progress: Callable[[int, int, str], None],
                    cancel_check: Callable[[], bool], timeout: int,
                    result_nodes: tuple[str, ...] = ()) -> list[bytes]:
        """阻塞等待一次生成完成，返回图片字节列表。进度通过回调上报。"""
        if self.s.comfy_mock:
            return self._mock_wait(on_progress, cancel_check)

        ws = None
        try:
            from websockets.sync.client import connect
            url = self.s.comfy_url.replace("http://", "ws://").replace("https://", "wss://")
            ws = connect(f"{url}/ws?clientId={self.client_id}", open_timeout=5)
        except Exception:
            ws = None  # WS 不可用则退化为纯轮询，不影响出图

        deadline = time.monotonic() + timeout
        last_step = 0
        try:
            while time.monotonic() < deadline:
                if cancel_check():
                    self.interrupt()
                    raise CancelledError("用户取消")
                if ws is not None:
                    try:
                        raw = ws.recv(timeout=0.15)
                        msg = json.loads(raw)
                        mtype, data = msg.get("type"), msg.get("data") or {}
                        if mtype == "progress" and data.get("prompt_id", prompt_id) == prompt_id:
                            step, total = int(data.get("value", 0)), int(data.get("max", 0))
                            last_step = step
                            on_progress(step, total, "running")
                        elif mtype == "execution_error" and data.get("prompt_id", prompt_id) == prompt_id:
                            ntype = str(data.get("node_type") or "未知节点").strip()
                            nid = str(data.get("node_id") or "?").strip()
                            raw_msg = " ".join(str(data.get("exception_message") or "执行错误").split())
                            raise ComfyExecutionError(
                                f"ComfyUI 节点 {ntype}(#{nid}) 失败: {raw_msg}{_friendly_exec_hint(raw_msg)}"[:480]
                            )
                        elif mtype == "executed":
                            on_progress(last_step, last_step or 1, "finishing")
                    except TimeoutError:
                        pass
                    except ComfyError:
                        raise
                    except Exception:
                        ws = None
                record = self.history(prompt_id)
                if record:
                    status = (record.get("status") or {}).get("status_str", "")
                    if status == "error":
                        raise ComfyExecutionError(format_comfy_status_error(record.get("status")))
                    infos = self._images_from_history(record, result_nodes)
                    if infos:
                        on_progress(100, 100, "saving")
                        return [self.view(i) for i in infos]
                time.sleep(0.25)
        finally:
            if ws is not None:
                try:
                    ws.close()
                except Exception:
                    pass
        raise ComfyError(f"等待生成超时（{timeout}s），prompt_id={prompt_id}")

    def _mock_wait(self, on_progress, cancel_check) -> list[bytes]:
        from PIL import Image, ImageDraw
        total = 8
        for step in range(1, total + 1):
            if cancel_check():
                raise CancelledError("用户取消")
            on_progress(step, total, "running")
            time.sleep(0.18)
        img = Image.new("RGB", (512, 640), (238, 241, 248))
        draw = ImageDraw.Draw(img)
        draw.rectangle((24, 24, 488, 616), outline=(120, 140, 180), width=2)
        draw.text((40, 60), "GACHA MOCK IMAGE", fill=(40, 60, 100))
        draw.text((40, 90), "ComfyUI offline smoke test", fill=(80, 100, 140))
        draw.text((40, 120), "offline smoke test", fill=(80, 100, 140))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return [buf.getvalue()]
