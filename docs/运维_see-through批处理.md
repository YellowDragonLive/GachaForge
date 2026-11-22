# 运维：see-through 分层 PSD 批处理（Windows）

适用范围：把本地 ComfyUI 出好的角色立绘，用 `X:/ai_tool/see-through` 拆成 2.5D rig 可用的分层 PSD。
本手册是唯一口径；工具目录不在 GachaForge 仓库内，脚本 upgrades 直接改工具目录里的文件。

## 目录与脚本

| 路径 | 作用 |
| --- | --- |
| `X:/ai_tool/see-through/workspace/batch_win.bat` | 一键入口：推理 + PSD Studio 后处理 |
| `.../batch_win.py` | 上述 bat 的实现：复制成 ASCII 名 → 逐张推理 → 逐张 Studio |
| `.../batch_studio_win.bat` / `.py` | 只对**已有批次**补跑 / 重跑 Studio（不推理，不吃显存） |
| `.../psd_studio_v2_4_turbo_20261121_2115/psd_studio.py` | PSD Studio v2.4 CLI，做去噪、领口三明治、头饰三明治、排序 |
| `.../target/` | 放输入图（中文名可以，内部复制成 t01/t02…） |
| `.../output/<时间戳>/` | tNN.psd / tNN_depth.psd / studio/tNN_clean.psd + 预览 |
| `.../log/<时间戳>/` | 输入副本 + map.tsv + 逐张日志 + timings.tsv + summary.txt |

Python 环境用 `C:/Users/13410/.conda/envs/see_through/python.exe`（torch2.8+cu128、cv2 4.13、numpy 2.2、Pillow 12）。
两个 bat 已把该路径放在探测列表第一位；显式指定用 `set PY=...`。Studio 子进程会清空 `PYTHONPATH`，避免 WorkBuddy shim 混入。

## 常用命令（PowerShell）

```powershell
$env:PY = 'C:\Users\13410\.conda\envs\see_through\python.exe'

# 新批次：target\ 里放图后，推理 + Studio 一条龙
& $env:PY 'X:\ai_tool\see-through\workspace\batch_win.py' 1024

# 已出好 PSD、只补 Studio（默认选 output 下最新批次）
& $env:PY 'X:\ai_tool\see-through\workspace\batch_studio_win.py' 20261122_182337

# 重跑某批（覆盖已有 *_clean.psd）；换排序 / 领口策略；加去色晕
& $env:PY 'X:\ai_tool\see-through\workspace\batch_studio_win.py' 20261122_182337 --force --order classic --collar skin_cut --decontam 3
```

也可以直接跑 bat（`& 'X:\...\batch_studio_win.bat' 20261122_182337`）。参数相同。

## 参数口径

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| 分辨率（位置参数） | 1024 | 8GB 卡上限约 1280；1024 峰值约 6.5GB |
| `--steps` | 30 | 扩散步数 |
| `--depth-res` | 768 | Marigold 伪深度分辨率 |
| `--seed` | 42 | 推理种子 |
| `--studio` / `--no-studio` | 开 | 老别名 `--fix` / `--no-fix` 等价，指向 Studio 而非废弃的 fix.py |
| `--order` | auto | Studio 排序：auto / depth / local_overlap / classic / arms_front / arms_back / hair_over_top / raw |
| `--collar` | auto | 领口：auto / skin_cut / depth_sandwich / off |
| `--decontam` | 0 | 边缘去色晕半径，0 关闭 |
| `--no-preview` | 关 | 只看 PSD、不合成 PNG 预览 |
| `--force` | 关 | 仅补跑脚本：`*_clean.psd` 已存在时仍重做 |

Studio 成功判据：退出码 0 + `*_clean.psd` 非空 + 日志含 `[ OK ]`；失败只写日志、原始 PSD 不动。

## 验收

1. `output/<批次>/studio/studio_status.tsv` 每行 `tNN OK ...`，无 FAIL。
2. `studio/tNN_clean.psd` 非空，`studio/tNN_clean.png` 目视：透明底、人物完整、领口无皮肤残留、头发/手臂前后关系正确。
3. `log/<批次>/summary.txt` 里推理状态全 OK；Studio 行 `N OK, 0 FAIL`。

## 坑

- **显存**：推理前先确认 8188 ComfyUI 没占显存（8GB 卡上 1024px 需 ~6.5GB）。用 GachaForge 的 `scripts/stop.sh` 或任务管理停掉，推理完再启动。只补 Studio 不需要 GPU。
- **Python 选错**：若 `PY` 落到 WorkBuddy/系统 Python 会缺 torch 直接失败；bat 已内置正确路径，仍失败就显式 `set PY`。
- **Linux 与 Windows 差别**：Linux `batch.sh` 必须用 `systemd-run --user` 包 Studio CLI（cv2 直接跑会段错误）；Windows 上实测直接调用正常，**不要**照搬 systemd-run。
- **原始 PSD 永不覆盖**：Studio 只写 `studio/tNN_clean.psd`；重跑用 `--force`，不删源文件。
- 输入图命名随意，但内部固定复制成 `tNN`，PSD 图层名保持 ASCII；中文名只出现在 `log/<批次>/inputs/map.tsv` 里做追溯。
