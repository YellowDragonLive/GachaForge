# -*- coding: utf-8 -*-
"""清掉运行数据，保留字典与配置 —— 开发期反复测试的固定入口。

    python scripts/clean_db.py                 # 只看清单，绝不改动（默认 dry-run）
    python scripts/clean_db.py --yes           # 执行
    python scripts/clean_db.py --yes --keep-images   # 只清库，图片留在原地
    python scripts/clean_db.py --db X:/tmp/t.db --yes  # 清指定的库（测脚本本身用）

与 scripts/reset_db.py 的分工：
  * reset_db  = 换库/换模型后重建：新空库 + 重新导入 568 池 32490 词条 + 回迁配置，
                几十秒起，只该在架构变更时用。
  * clean_db  = 只把「跑出来的东西」清掉：抽卡 / 任务 / 图片 / 概念 / 事件，
                字典（pools / pool_items）、配方（recipes）、参数预设（gen_profiles）一律不动。
                开发期每轮测试前都跑它，几秒完成，库回到刚导入完的样子。

安全口径（与项目其它清理脚本一致）：
  * 默认 dry-run，必须显式 --yes 才写；
  * 先把整库备份到 data/archive/clean-<时间戳>/gacha.db（SQLite backup API，
    WAL 未落盘也能拿到一致快照），再动数据；
  * 图片**移动**到同一归档目录下，不物理删除，可整目录搬回；
  * 库不对（没有 pools 表 / pools 是空的）直接拒绝，避免指错文件把别的库清了。

手册见 docs/运维_启动与验收.md「清洗运行数据」。
"""
from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

IMG_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}

# 反向口径：只声明「必须保留」的配置表，库里其余表一律视为运行数据清空。
# 这样新增业务表（job_snapshots / slot_extras / 以后的任何表）自动纳入 clean all，
# 不再靠手工往清单里补——清单式维护已经连续漏了 slot_extras 和 job_snapshots，
# 两次都是 rowid 复用后撞 UNIQUE 让接口 500。白名单是唯一需要人工维护的东西。
KEEP_TABLES = {
    "pools": "池定义",
    "pool_items": "池内词条（字典，重建要几十秒，绝不能丢）",
    "pool_facets": "池内切片定义（可选字典）",
    "pool_item_facets": "词条↔切片关联（可选字典）",
    "pool_absorption": "细池收编映射（可选字典）",
    "recipes": "配方（含自建）",
    "gen_profiles": "参数预设投影（真相在 backend/presets/gen_profiles.json，启动从文件全量重建；保留作配方外键锚点）",
    "profile_params": "预设专有参数投影（clip/vae 真相已在预设文件里平铺）",
    "import_batches": "字典导入批次",
    "alembic_version": "迁移版本",
}


def clear_tables(con: sqlite3.Connection) -> list[str]:
    """当前库里除白名单外的所有表，按子表优先排序（父表靠后）。

    清库时外键已关闭（全删不依赖 CASCADE），顺序对结果无影响；仍按父表靠后
    排，只为输出可读 + 万一将来改回开外键时不会立刻炸。
    """
    names = [r[0] for r in con.execute(
        "select name from sqlite_master where type='table' "
        "and name not like 'sqlite_%'")]
    targets = [n for n in names if n not in KEEP_TABLES]
    # 父表（被引用）排后面：child.first
    parents = set()
    for n in targets:
        for fk in con.execute(f'pragma foreign_key_list("{n}")'):
            if fk[2] in targets:
                parents.add(fk[2])
    targets.sort(key=lambda n: (n in parents, n))
    return targets


def db_path_from_env() -> Path:
    try:
        from backend.app.config import get_settings, load_dotenv  # noqa: WPS433
        load_dotenv()
        p = Path(get_settings().db_path)
    except Exception:  # 配置还没建好时也要能用
        p = Path("data/gacha.db")
    return p if p.is_absolute() else ROOT / p


def image_dirs() -> list[Path]:
    out = [ROOT / "data" / "outputs", ROOT / "data" / "thumbs"]
    return [p for p in out if p.is_dir()]


def count_rows(con: sqlite3.Connection, table: str) -> int:
    try:
        return con.execute(f'select count(*) from "{table}"').fetchone()[0]
    except sqlite3.Error:
        return -1


def scan_images() -> list[Path]:
    """按目录扫，不按库里的记录：测试时手工扔进去的图也要一起归档。"""
    files: list[Path] = []
    for base in image_dirs():
        files.extend(sorted(p for p in base.rglob("*")
                            if p.is_file() and p.suffix.lower() in IMG_EXTS))
    return files


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    ap = argparse.ArgumentParser(description="清运行数据，保留字典与配置")
    ap.add_argument("--db", default="", help="库路径，默认取 GACHA_DB_PATH")
    ap.add_argument("--yes", action="store_true", help="真的执行（不加只打印清单）")
    ap.add_argument("--keep-images", action="store_true", help="只清库，图片留在原地")
    ap.add_argument("--no-vacuum", action="store_true", help="跳过 VACUUM（服务在跑时可跳过）")
    ap.add_argument("--archive-dir", default="",
                    help="备份/归档根目录，默认 data/archive；冒烟测试指向临时目录以零污染正式目录")
    args = ap.parse_args()

    db = Path(args.db) if args.db else db_path_from_env()
    if not db.is_absolute():
        db = ROOT / db
    if not db.is_file():
        print(f"[clean] 库不存在：{db}")
        return 2

    con = sqlite3.connect(db)
    try:
        # 关外键：clean all 要把白名单外的表全删光，不依赖 CASCADE、也不在乎
        # 父子顺序；开着外键反而会被 NO ACTION 约束（如 images→generation_jobs）
        # 挡住删除。孤儿不会因此产生——反向白名单保证每张运行表都 delete 一遍，
        # 后面的零残留校验会兜底。
        con.execute("pragma foreign_keys=OFF")
        # 指错库的兜底：字典表必须存在且有内容，否则多半不是这个项目的库。
        names = {r[0] for r in con.execute(
            "select name from sqlite_master where type='table'")}
        if "pools" not in names or "pool_items" not in names:
            print(f"[clean] 拒绝执行：{db} 里没有 pools/pool_items，不像工作台的库")
            return 2
        if count_rows(con, "pool_items") <= 0:
            print(f"[clean] 拒绝执行：{db} 的 pool_items 是空的（字典没导入），"
                  "清完会变成一个没词可抽的库")
            return 2

        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        archive_root = (Path(args.archive_dir) if args.archive_dir
                        else ROOT / "data" / "archive")
        if not archive_root.is_absolute():
            archive_root = ROOT / archive_root
        archive = archive_root / f"clean-{stamp}"
        files = [] if args.keep_images else scan_images()

        print(f"[clean] 库        : {db}")
        print(f"[clean] 归档目录  : {archive}")
        print()
        targets = clear_tables(con)
        print("将要清空（运行数据 = 库里除白名单外的所有表）：")
        total = 0
        for table in targets:
            n = count_rows(con, table)
            if n:
                total += n
            print(f"  {n:>7} 行  {table}")
        print(f"  {total:>7} 行  合计（{len(targets)} 张表）")
        print()
        print("保留不动（字典与配置白名单）：")
        for table, desc in KEEP_TABLES.items():
            print(f"  {count_rows(con, table):>7} 行  {table:<22} {desc}")
        print()
        if args.keep_images:
            print("图片：保留原地（--keep-images）")
        else:
            print(f"图片：{len(files)} 个文件将移动到 {archive}/")

        if not args.yes:
            print("\n[clean] dry-run：什么都没改。确认无误后加 --yes 执行。")
            return 0

        # ---- 1. 先备份整库 ----
        archive.mkdir(parents=True, exist_ok=True)
        bak = archive / "gacha.db"
        out = sqlite3.connect(bak)
        try:
            con.backup(out)
        finally:
            out.close()
        print(f"\n[clean] 已备份整库 → {bak}（{bak.stat().st_size / 1048576:.1f} MB）")

        # ---- 2. 移走图片 ----
        moved = 0
        for src in files:
            try:
                rel = src.resolve().relative_to(ROOT.resolve())
            except ValueError:
                rel = Path("external") / src.name
            dest = archive / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dest))
            moved += 1
        if not args.keep_images:
            print(f"[clean] 已归档图片 {moved}/{len(files)} 个")

        # ---- 3. 删行（一个事务，失败全回滚）----
        # 外键已关闭，逐表 DELETE；targets 已覆盖白名单外所有表，顺序不影响结果。
        with con:
            for table in targets:
                con.execute(f'delete from "{table}"')
        con.execute("pragma wal_checkpoint(truncate)")

        # ---- 3b. clean all 校验：白名单外必须一张不剩 ----
        # 这是防「又漏一张表」的闸门：将来有人加新表又忘了归类，这里会直接报错，
        # 而不是等 rowid 复用后以 UNIQUE 冲突的形式在接口层暴雷。
        leftover = [(t, count_rows(con, t)) for t in clear_tables(con)
                    if count_rows(con, t) > 0]
        if leftover:
            print(f"[clean] 失败：以下运行表未清空（可能被外键挡住）：{leftover}")
            return 3
        print(f"[clean] 运行数据已清空（{len(targets)} 张表校验为零）")

        # ---- 4. 压实 ----
        if not args.no_vacuum:
            try:
                con.execute("vacuum")
                print("[clean] VACUUM 完成")
            except sqlite3.Error as e:  # 服务在跑时会被锁，不影响结果
                print(f"[clean] VACUUM 跳过（{e}）")

        print()
        print("清空后：")
        for table in targets[:4]:
            print(f"  {count_rows(con, table):>7} 行  {table}")
        print(f"  库体积 {db.stat().st_size / 1048576:.1f} MB")
        print(f"\n[clean] 完成。回滚：把 {archive} 下的文件按相对路径搬回原处。")
        return 0
    finally:
        con.close()


if __name__ == "__main__":
    sys.exit(main())
