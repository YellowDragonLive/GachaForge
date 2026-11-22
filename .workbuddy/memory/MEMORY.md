# 项目长期约定 · GachaForge（X:/image，Linux 挂载于 /mnt/x/image）

## 交互 / UI
- 抽象概念用**缩略图**呈现，但按需悬浮：列表页零 `<img>`，hover/focus 浮一张代表图；点概念进详情页看 ≤50 张。缩略图同时是更快的选择控件。
- 缩略图主数据源是抽卡数据库自身（`draw_slots/draw_slot_tags → image_assets → images.thumb_path` + checkpoint/LoRA，物化到 `concepts/concept_images`），随使用自生长；外部画师样图只作冷启动，不搬 3.2GB 原图。`images.rating`/`favorite` 决定封面分（rating×2 + favorite×5 + 新鲜度）。
- **现成图 / 人工挑过的图永远优先于随机生成封面**（`loadPortrait` 已反转此优先级）；所有「现成 vs 生成」竞争都按此判。状态栏立绘常驻（按需悬浮的唯一例外，要和出图直接对照）：先 `data/char_thumbs/` 角色参考图 → 概念封面 → 线稿；取 key 走条目英文 `tags`（剥人数、去反斜杠小写），**不能用中文 `label`**。立绘铺在小人底下当底图，生图成功后清 `state.portraits`。
- 后端能枚举的值一律点选，不写表达式/JSON（手写只作 `<details>` 逃生口）；自然语言描述是 AI 入口但要给预设 chip。过滤必须暴露被过滤掉的东西（warnings + 空槽位）。
- **UI/UE 从使用路径倒推**，目标是步数与跳页最少，按任务而非功能组织页面，反馈内联、跳页归零（2026-11-16 已把「抽卡→看图」10 步 3 跳压到 3 步 0 跳）。只调版式不算 UE 优化。
- **装配默认全关**（`gacha_assembly_v2`，改默认必须升 key）；全关回落配方/全池随机。装配有内容时忽略配方与全局过滤。人数 = 人物卡张数，`count_tags` 由面板统一写并剥掉条目自带计数 tag（否则多人永远画成一人）。部位点击复用 `data-act="asm-open" data-key`；格 ↔ 部位双向高亮用纯 CSS `:has()`。
- 抽象东西画成形状：人物=纸娃娃（头顶铭牌 / 左发型·衣着 / 中虚线小人 / 右表情·装备 / 脚下动作，左右列虚线连身体，三态画在身上）；场景点画面=背景、三色点=画风、画框=构图。0 张卡也摆占位小人。
- 池推荐 `rankPools/poolScore`：strong/weak 两级关键词 + `POOL_OFF_TOPIC` 压制 + `POOL_CURATED` 微加 + 条目数 log 微调；禁用池不进推荐。chip 行 = 前 8 + 完整下拉兜底，打开落在匹配度最高池，选中池即使 8 名外也提首。
- 长列表旁必有快速筛选 input：空格分词 AND、`_`≡空格、子串；前端 `matchQuery` 与后端 `_q_clauses` 同语义；Enter 选第一命中，没选过时自动落在第一命中。抽卡条目搜索即跨池，点 chip 才锁池。
- 「全部」不能取 id 前 N 条：`list_items` 每池取 3 条（≥2）再按池大小降序，前端可点组头。单池模式行内不重复池名。
- 意群：场景=1、人物N=N+1；同意群 prompt 必须相邻，不用括号（A1111 括号是 ×1.1 权重）。汉化 = 本地 map `data/vocab/danbooru-cn.json`，写进 prompt 永远英文 tag，中文绝不入 prompt。
- **病根是「一个池装多个维度」**：不拆池、不做 `-bald` 排除语法，用 `pool_facets` 切片（组内互斥、组间 AND、不选=整池）。单档组要留；`catch_rest` 不落库；收编细池先补粗池缺条目再隐藏入口。规则 `backend/app/core/facet_rules.json`，`scripts/build_facets.py`，手册 `docs/运维_池内切片.md`。多维 chip 用「组名一列 + 档位一列」网格，切片 chip 虚线弱一档。
- 「随机」标范围且范围归槽位：`pool`/`pool_slug` 存槽位，全局 `pickerPool` 只是一次浏览；slug 精确命中（中文名子串匹配会串池）；冷存池不进随机；锁定值自带 `pick_tags`，不随换池失效。
- 一抽 = 一张任务卡（编号 + 状态 + 顶部渐变条 + 进度），状态变化只刷 `[data-state-for]`/`[data-flag-for]`，不重建整卡（否则 textarea 失焦、滚动丢失）。
- 多模型 workflow：三模型共用本机 ComfyUI，差异只在 `WorkflowSpec`（`backend/app/core/workflow.py` + `backend/workflows/*.spec.json`）；加模型=加两份 JSON，不改主链路；无 spec 降级 SDXL 兼容模式。

## 架构
- 前端零框架零构建（原生 ESM，`widgets.js` 零 import）；后端 FastAPI + SQLite；一条启动脚本起全套，不新增常驻服务。
- 本地 AI 优先，ComfyUI `:8188` 本地推理，不联网不装云端 SDK。语义抽卡 = 构建期离线算向量 + 运行期 numpy 余弦；索引 `data/semantics/`、权重 `data/models/`，不入库不进 git，缺依赖优雅降级。
- v2 关系化为单一事实源：`draw_slots/draw_slot_tags`、`draw_profiles/session_loras/session_recipes`、`image_assets`、`concepts/concept_images` 取代 `*_snapshot_json`；旧库只读归档不升级。只加表不改表：`job_snapshots`/`profile_params`/`slot_extras`。
- 清库重建走 `scripts/reset_db.py`（dry-run → 备份 → 移动归档 → 按名字回迁配置）；开发期清库用 `scripts/clean_db.py`（反向白名单 `KEEP_TABLES` 保留字典/facet/配方/预设/profile_params/导入批次/alembic，其余动态枚举清空 + 零残留校验，`PRAGMA foreign_keys=OFF`）。**绝不手列要清哪些表**。以别表自增主键做唯一键的子表写入必须 upsert/先删同键旧行（rowid 复用必撞 UNIQUE）；孤儿用 `scripts/repair_slot_extras.py` 修。
- 运行环境 / 依赖 / 模型权重全在项目内、不下载不进 git：`runtime/python`、`vendor/pydeps/`、`data/models/`。`start.bat` 探测 `GACHA_PYTHON` → `runtime/python/python.exe` → `.venv` → PATH，并把 `PYTHONPATH` 覆盖为 `vendor/pydeps`（WorkBuddy shim 会混入）。Linux 对应 `start.sh`。
- 净化在出图出口：`strip_weights`/`strip_detail_weights` 只在 `run_recipe`/`build_prompt` 剥，`pool_items` 一字不改；`clean_weights.py` 默认只读，`--apply` 才写库，`--restore` 回滚。

## 工程
- 代码落盘即 `git commit`，中文信息（改了什么 / 为什么 / 怎么验证），独立改动拆多个 commit。
- 高频操作先写 `scripts/` 脚本 + `docs/运维_*.md` 手册，手册是唯一口径，流程变了改手册和脚本。
- 冒烟测试用 `%TEMP%` 临时库副本隔离，绝不污染正式库；验证数据按 id 精确清理。
- Pydantic 部分更新要么带回原字段要么 API 层 `model_dump(exclude_unset=True)`；前端新增请求字段必须在 schema 声明（装配类统一 `ConfigDict(extra="allow")`）——字段被 `extra="ignore"` 吃掉时前端/日志/接口全不报错。
