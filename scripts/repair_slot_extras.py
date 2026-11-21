# -*- coding: utf-8 -*-
"""清理所有外键孤儿行（清库脚本曾漏清关联表留下的无主数据）。

背景：老版 clean_db 用清单式清空，连续漏了 slot_extras 和 job_snapshots。
主表清空后子表残留孤儿；SQLite 主键不带 AUTOINCREMENT、rowid 复用后，
新行拿到相同 id 撞 uq_slot_extra / ix_job_snapshots_job_id，接口直接 500。

本脚本按「外键关系 + slot_extras 特殊语义」自动找出所有孤儿：
  * 外键子表：子表.外键列 的值在父表主键里不存在 → 孤儿；
  * slot_extras：slot_kind 决定它引用哪张主表（该字段本身不是外键）。

用法：
  python scripts/repair_slot_extras.py            # 只看清单，不删（默认）
  python scripts/repair_slot_extras.py --apply    # 备份后真删

只删「父表里已不存在对应记录」的孤儿，绝不碰仍被引用的行。默认 dry-run。
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app.config import get_settings, load_dotenv  # noqa: E402

# slot_extras.slot_id 不是外键，按 slot_kind 决定它引用哪张主表
SLOT_EXTRA_SOURCES = {
    "session_recipe": "session_recipe_slots",
    "draw": "draw_slots",
}


def find_orphans(con: sqlite3.Connection) -> list[tuple[str, str, int]]:
    """返回 (子表, 说明, 孤儿行数)，只列有孤儿的表。"""
    out: list[tuple[str, str, int]] = []
    tables = [r[0] for r in con.execute(
        "select name from sqlite_master where type='table' "
        "and name not like 'sqlite_%'")]

    # 1) 真正的外键关系
    for table in tables:
        for fk in con.execute(f'pragma foreign_key_list("{table}")'):
            child_col, parent, parent_col = fk[3], fk[2], fk[4]
            if parent not in tables:
                continue
            try:
                n = con.execute(
                    f'select count(*) from "{table}" where "{child_col}" is not null '
                    f'and "{child_col}" not in (select "{parent_col}" from "{parent}")'
                ).fetchone()[0]
            except sqlite3.Error:
                continue
            if n:
                out.append((table, f"{child_col} → {parent}.{parent_col}", n))

    # 2) slot_extras 的伪外键
    for kind, parent in SLOT_EXTRA_SOURCES.items():
        if parent not in tables:
            continue
        n = con.execute(
            'select count(*) from slot_extras where slot_kind=? and slot_id not in '
            f'(select id from "{parent}")', (kind,)).fetchone()[0]
        if n:
            out.append(("slot_extras", f"slot_kind={kind} → {parent}.id", n))

    return out


def delete_orphans(con: sqlite3.Connection) -> int:
    """删除所有孤儿行，返回删除条数。"""
    removed = 0
    tables = [r[0] for r in con.execute(
        "select name from sqlite_master where type='table' "
        "and name not like 'sqlite_%'")]
    for table in tables:
        for fk in con.execute(f'pragma foreign_key_list("{table}")'):
            child_col, parent, parent_col = fk[3], fk[2], fk[4]
            if parent not in tables:
                continue
            try:
                cur = con.execute(
                    f'delete from "{table}" where "{child_col}" is not null '
                    f'and "{child_col}" not in (select "{parent_col}" from "{parent}")')
                removed += cur.rowcount
            except sqlite3.Error:
                pass
    for kind, parent in SLOT_EXTRA_SOURCES.items():
        if parent in tables:
            cur = con.execute(
                'delete from slot_extras where slot_kind=? and slot_id not in '
                f'(select id from "{parent}")', (kind,))
            removed += cur.rowcount
    return removed


def main() -> int:
    ap = argparse.ArgumentParser(description="清理所有外键孤儿行")
    ap.add_argument("--apply", action="store_true", help="备份后真删；默认只预览")
    args = ap.parse_args()

    load_dotenv()
    s = get_settings()
    db = Path(s.db_path)
    if not db.is_absolute():
        db = ROOT / db
    if not db.is_file():
        print(f"[repair] 数据库不存在: {db}")
        return 2

    con = sqlite3.connect(db)
    try:
        orphans = find_orphans(con)
        print(f"[repair] 发现 {len(orphans)} 组孤儿行：")
        for table, desc, n in orphans:
            print(f"  {table:<24} {desc:<44} {n} 行")
        if not orphans:
            print("[repair] 无孤儿，无需修复。")
            return 0
        if not args.apply:
            print("\n[repair] 这是预览。确认要删请加 --apply（会先备份）。")
            return 0

        backup_dir = ROOT / "data" / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        dest = backup_dir / f"gacha_before_repair_{datetime.now():%Y%m%d_%H%M%S}.db"
        with sqlite3.connect(dest) as out:
            con.backup(out)
        print(f"\n[repair] 已备份: {dest} ({dest.stat().st_size / 1024:.0f} KB)")

        with con:
            removed = delete_orphans(con)
        print(f"[repair] 已删除 {removed} 条孤儿行")
        left = find_orphans(con)
        print(f"[repair] 清理后孤儿组数: {len(left)}")
        print(f"[repair] 回滚：python scripts/backup_db.py --restore {dest.name}")
        return 0
    finally:
        con.close()


if __name__ == "__main__":
    raise SystemExit(main())
