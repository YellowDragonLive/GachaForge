# -*- coding: utf-8 -*-
"""清理 slot_extras 孤儿行（清库脚本曾漏清它留下的无主数据）。

背景：slot_extras.slot_id 指向 draw_slots / session_recipe_slots 的主键，
但不是外键、无级联。老库清库时只清了主表，slot_extras 留下成千上万条孤儿行；
SQLite 主键不带 AUTOINCREMENT、rowid 复用后，新槽位拿到相同 id 会撞
uq_slot_extra(slot_kind, slot_id)，建会话直接 500。

用法：
  python scripts/repair_slot_extras.py            # 只看清单，不删（默认）
  python scripts/repair_slot_extras.py --apply    # 备份后真删

只删「主表里已不存在对应 slot」的孤儿行，绝不碰仍被引用的记录。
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

# (slot_kind, 主表名)：这两个 kind 的 slot_id 必须能在主表里找到
SOURCE_TABLES = (
    ("session_recipe", "session_recipe_slots"),
    ("draw", "draw_slots"),
)


def orphan_rows(con: sqlite3.Connection) -> list[tuple[str, int]]:
    """返回 (slot_kind, slot_id) 孤儿清单，按 kind/id 排序。"""
    out: list[tuple[str, int]] = []
    for kind, table in SOURCE_TABLES:
        rows = con.execute(
            f'select distinct e.slot_id from slot_extras e '
            f'where e.slot_kind=? and e.slot_id not in (select id from "{table}") '
            f'order by e.slot_id', (kind,)).fetchall()
        out.extend((kind, int(r[0])) for r in rows)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="清理 slot_extras 孤儿行")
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
        total = con.execute("select count(*) from slot_extras").fetchone()[0]
        orphans = orphan_rows(con)
        print(f"[repair] slot_extras 共 {total} 行，其中孤儿 {len(orphans)} 个：")
        for kind, sid in orphans[:20]:
            print(f"  {kind:16} slot_id={sid}")
        if len(orphans) > 20:
            print(f"  ... 其余 {len(orphans) - 20} 个省略")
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
        print(f"[repair] 已备份: {dest} ({dest.stat().st_size / 1024:.0f} KB)")

        removed = 0
        with con:
            for kind, _table in SOURCE_TABLES:
                cur = con.execute(
                    'delete from slot_extras where slot_kind=? and slot_id not in '
                    '(select id from "%s")' %
                    dict(SOURCE_TABLES)[kind], (kind,))
                removed += cur.rowcount
        print(f"[repair] 已删除 {removed} 条孤儿行")
        left = con.execute("select count(*) from slot_extras").fetchone()[0]
        print(f"[repair] slot_extras 现有 {left} 行")
        print(f"[repair] 回滚：python scripts/backup_db.py --restore {dest.name}")
        return 0
    finally:
        con.close()


if __name__ == "__main__":
    raise SystemExit(main())
