# 分层 PSD 高清化 → Live2D（2026-11-23）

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

## 六、复现与文件

- 诊断：`X:/ai_tool/see-through/workspace/psd_upscale_turbo_v2_1/psd_diag.py`
- 超分：`X:/ai_tool/see-through/workspace/psd_upscale_turbo_v2_1/psd_upscale_turbo.py`（工具目录，不进本仓库；本次新增 `--decontam`）
- 产物：`data/outputs/upscale_bench_20261123/psd_hd/`（含 3 张交付 PSD + 对比图 + 去色晕对比）
