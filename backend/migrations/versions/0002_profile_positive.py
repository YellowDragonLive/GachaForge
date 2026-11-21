# -*- coding: utf-8 -*-
"""预设与会话快照增加 positive（正向提示词前缀）列。

revision: 0002_profile_positive
down_revision: 0001_v2_relational

为什么：
See-through 立绘要求「每次抽卡都带固定的正向约束」（solo / upper body /
arms away from body / cel shading…）。装配模式下配方的 fixed_head 会被硬编码
覆盖，所以这层约束必须挂到预设上，与 negative 对称。SQLite 的 create_all
不会给已存在的表补列，用幂等的 ALTER TABLE 增量加列；新库由 0001 的
create_all 直接带列，这里检测后跳过。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from alembic import op
from sqlalchemy import inspect, text

revision = "0002_profile_positive"
down_revision = "0001_v2_relational"
branch_labels = None
depends_on = None

# (表名, 列名)：两张表都要带，快照表用于会话可复现。
TARGETS = (("gen_profiles", "positive"), ("draw_profiles", "positive"))


def _add_if_missing(table: str, column: str) -> None:
    cols = {c["name"] for c in inspect(op.get_bind()).get_columns(table)}
    if column not in cols:
        op.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} TEXT NOT NULL DEFAULT ''"))


def upgrade() -> None:
    for table, column in TARGETS:
        _add_if_missing(table, column)


def downgrade() -> None:
    # SQLite 3.35+ 支持 DROP COLUMN；老版本忽略，留冗余列不影响功能。
    for table, column in TARGETS:
        try:
            op.execute(text(f"ALTER TABLE {table} DROP COLUMN {column}"))
        except Exception:
            pass
