# 分层 PSD 高清化 → Live2D（2026-11-23）

> **口径更新（2026-11-23 下午）**：首选「合成引导细节注入」（第七节），不再用第二节的逐层 SR 作为交付。
> 逐层 SR 会让每层独立生成边缘、拼回去有"奇怪边界"；合成引导注入把所有层的可见像素统一到一张高清整图，从根上消除层间缝。第二至六节保留作为历史方法与诊断依据。

## 一、先纠正一个误判：t02 不是坏图

用户给的 `t02_clean.png`（色块错乱观感）曾疑似拆层错误。诊断结论：

- 用 `psd_diag.py` 把 `t02_clean.psd` 重新合成，与原始出图 `03_t153_anchor_black.png` 对比，合成忠实原图；`back hair` 单独层干净、没有混进衣服/皮肤。
- t02 的"色块感"是**画师 t153（na tarapisu153）本身的平涂/色块画风**，原图即如此，不是 PSD 拆坏。
- 三张 PSD 图层都健康：t02=13 层、t03=15 层、t04=17 层，命名规范（back hair / front hair / face / irides / eyelash / eyebrow / nose / mouth / neck / ears / topwear / bottomwear / legwear / handwear / objects）。

诊断图：`data/outputs/upscale_bench_20261123/psd_diag/{t02,t03,t04}_diag.png`。

## 二、正确处理路径（已实测）

对分层 PSD 要**逐层超分**，不能先合成再超分——后者会毁掉透明度、无法拆回 Live2D 部件。沿用上一轮测试结论里性价比最高的 S2（4x-UltraSharp），并用 `psd_upscale_turbo.py` 的 `comfyui` 引擎直接处理分层 PSD。

```bash
PY='C:/Users/13410/.conda/envs/see_through/python.exe'
TOOL='X:/ai_tool/see-through/workspace/psd_upscale_turbo_v2_1/psd_upscale_turbo.py'
SRC='X:/ai_tool/see-through/workspace/output/20261122_182337/studio/t04_clean.psd'
OUT='X:/image/data/outputs/upscale_bench_20261123/psd_hd/t04_clean_2x_dc2.psd'

"$PY" "$TOOL" "$SRC" -o "$OUT" --engine comfyui --scale 2.0 --decontam 2 --preview
```

参数：`--engine comfyui`（4x-UltraSharp 逐层 SR）、`--scale 2.0`（1024→2048）、`--decontam 2`（边缘去白晕，见下）、`--preview`（出对比图）。

批量：把 `SRC` 换成目录即可一次处理里面所有 PSD（自动跳过 `_depth.psd`）；CPU -only 环境用 `--engine cv-anime`（快但细节弱）。

## 三、实测结果

| 图 | 原层 | 输出 | 耗时 | 大小 | 结构校验 |
| --- | --- | --- | --- | --- | --- |
| t02 | 13 层 | 2048² | 22.7s | 10.1MB | 层名全匹配、无空层、坐标偏差≤3px |
| t03 | 15 层 | 2048² | 18.0s | 9.4MB | 同上 |
| t04 | 17 层 | 2048² | 22.1s | 11.9MB | 同上 |

- 细节：虹膜高光、睫毛、发丝、衣料褶皱明显提升；色块画风的 t02 风格保留、无噪点爆炸。
- 结构：层数/名称/顺序完全保持，坐标按 2× 缩放；关键层（eye/face/nose）偏差 ≤1px（SR 后 alpha 边缘 trim 的正常收缩，约 0.1%，不影响 Live2D 对位）。
- **不要用 S4（SDXL 脸部精修）**：上一轮已验证锐度反降、五官漂移；对分层 PSD 更会因 composite-aligned 传回造成层间不一致。

## 四、新增 `--decontam`：解决 Live2D 透明层白边

4x-UltraSharp 会把半透明边缘 RGB 提亮，透明图层放到深色背景上会显出一圈白边。`psd_upscale_turbo.py` 新增 `--decontam N`：只把 `0<alpha<255` 的边缘像素 RGB 向内腐蚀 N px，完全不透明区域不动（保留全部 SR 细节）。

- 推荐 `--decontam 2`（2048 画布）。`t02_decontam_compare.png` 在深色背景下对比：白边明显收敛，无锯齿/缺损。
- 底层新增 `erode_rgb_edge()`，`process_layer` / `upscale_psd_file` / CLI 参数链已接通。

## 五、Live2D 落地清单

1. 交付 PSD：`data/outputs/upscale_bench_20261123/psd_hd/{t02,t03,t04}_clean_2x_dc2.psd`（2048²，去色晕版）。
2. Cubism 导入后：层名已是英文规范，可直接对应「髪/顔/目/口/体」分组；眼睛的 irides/eyelash/eyebrow 已分层，无需再手动拆。
3. 注意：`arms/body` 是合并的一层（see-through 源头如此）。若要做手臂摆动，需在 Cubism 里用形变网格（Deformer）而非指望 PSD 里已有独立手臂层。
4. 2048² 对 2.5D 口播够用；若上 4K 显示，可再跑一次 `--target 4096`（显存/时间翻倍，当前 3060 Ti 8GB 需先释放 ComfyUI 占用）。

## 六、复现与文件（逐层 SR 历史方法）

- 诊断：`X:/ai_tool/see-through/workspace/psd_upscale_turbo_v2_1/psd_diag.py`
- 超分：`X:/ai_tool/see-through/workspace/psd_upscale_turbo_v2_1/psd_upscale_turbo.py`（工具目录，不进本仓库；本次新增 `--decontam`）
- 产物：`data/outputs/upscale_bench_20261123/psd_hd/`（含 3 张交付 PSD + 对比图 + 去色晕对比）

## 七、合成引导细节注入（当前首选，解决"奇怪边界"）

### 为什么逐层 SR 会有边界

用户看了 3×2 对比图反馈"有明显奇怪边界"。根因：**每个图层单独送神经网络超分时只是一堆孤立碎片**，模型在每层边缘各自 hallucinate 细节，层与层拼回去边缘对不齐 → 奇怪边界。层间 alpha 重叠实测高达 57–69%，问题被放大。

### 用户思路与采用方案

用户提出：「高清化的图片有很好的细节，把这些细节放进图层，例如眼睛高清化后放进眼睛层」。成立。落地时试了两版：

1. **整图回填（`psd_composite_refill.py`，弃用）**：整图合成→bleed RGB→全局 SR 一张→每层 RGB 直接取该高清整图 bbox 处像素、alpha 数值放大。合成后几乎逐像素等于高清整图（MSE 0.1–0.8），但因为层间大量重叠，**下层在重叠区偷了上层的颜色**，Live2D 里单独移动部件会露馅。
2. **选择性细节注入（`psd_detail_inject.py`，采用）**：每层保留**自己的内容**（层内 bleed + Lanczos 放大），只把全局 SR 的高频增量 `delta = 高清整图 − Lanczos(合成图)` 按 **owner 蒙版**（每个像素只归 alpha 最大的那一层）注入。眼睛层拿到虹膜/高光细节，但不会混进刘海色。再 `--decontam 2` 收敛白边。

```bash
PY='C:/Users/13410/.conda/envs/see_through/python.exe'
TOOL='X:/ai_tool/see-through/workspace/psd_upscale_turbo_v2_1/psd_detail_inject.py'
SRC='X:/ai_tool/see-through/workspace/output/20261122_182337/studio'
OUT='X:/image/data/outputs/upscale_bench_20261123/psd_inject'

"$PY" "$TOOL" "$SRC" --batch --decontam 2 --preview
# 单张："$PY" "$TOOL" t04_clean.psd -o "$OUT/t04_clean_inject.psd" --preview
```

参数：`--strength 1.0`（细节注入强度，可 0.6–1.2 微调）、`--owner-thresh 32`（owner 蒙版 alpha 下限）、`--decontam 2`（边缘去色晕）、`--preview`（三格对比图）。整图 SR 固定用 4x-UltraSharp 一次（完整上下文，细节最好）。

### 实测结果（5 张全批）

| 图 | 层 | 输出 | 耗时 | 大小 | recomposite MSE |
| --- | --- | --- | --- | --- | --- |
| t01 | 15 | 2048² | 13.7s | 10.8MB | 45.4 |
| t02 | 13 | 2048² | 14.6s | 10.8MB | 39.7 |
| t03 | 15 | 2048² | 13.5s | 10.9MB | 34.2 |
| t04 | 17 | 2048² | 14.3s | 13.3MB | 22.1 |
| t05 | 14 | 2048² | 14.1s | 11.5MB | 27.8 |

- MSE 22–45 属**预期**：注入版不再逐像素等于合成图（那是回填版的特性），而是每层保留自身内容、只共享高频细节，Live2D 部件可独立变换。
- 结构校验：层名/顺序全匹配、无空层、坐标 ×2；关键层（eye/face 等）零偏差，仅个别衣饰层 1–2px alpha trim 收缩。
- 细节与边界：虹膜/睫毛/发丝高光更锐利，深色背景下无白边、无层间裂缝，五官无重绘漂移（对比 `psd_hd/edge_zoom_old_vs_new.png`、`psd_hd/inject_face_before_after_3x2.png`）。
- 全局 SR 那张透明区有 bleed 灰紫残影，属于细节源，会被各层 alpha 裁掉，不会出现在交付 PSD。

### 当前交付

`data/outputs/upscale_bench_20261123/psd_inject/{t01..t05}_clean_inject.psd`（2048²，5 张），对比图 `psd_hd/inject_before_after_3x2.png` / `inject_face_before_after_3x2.png`。工具脚本 `psd_detail_inject.py` 在工具目录，不进本仓库。
