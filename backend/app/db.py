# -*- coding: utf-8 -*-
"""SQLAlchemy engine / session / Base。SQLite 开启 WAL 与外键。"""
from __future__ import annotations

from collections.abc import Generator

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import get_settings


class Base(DeclarativeBase):
    pass


_settings = get_settings()
engine = create_engine(
    _settings.db_url,
    connect_args={"check_same_thread": False},
    pool_pre_ping=True,
    future=True,
)


@event.listens_for(engine, "connect")
def _sqlite_pragmas(dbapi_conn, _record):
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA foreign_keys=ON")
    cur.execute("PRAGMA busy_timeout=5000")
    cur.close()


SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False,
                            class_=Session)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    """由 Alembic 迁移建表；这里只做兜底（开发期直接跑也安全）。"""
    from . import models  # noqa: F401  确保模型注册到 metadata
    Base.metadata.create_all(bind=engine)
    # create_all 不给已存在的表补列。0002_profile_positive 已经写好 ALTER TABLE，
    # 但 start.bat / 测试入口都只调这里，所以补列的幂等兜底必须落在同一处，
    # 否则旧库（含 %TEMP% 冒烟副本）会在 SELECT gen_profiles.positive 时直接炸。
    with engine.begin() as conn:
        cols_by_table = {}
        for table, column in (("gen_profiles", "positive"),
                              ("draw_profiles", "positive")):
            if table not in cols_by_table:
                cols_by_table[table] = {c["name"] for c in inspect(conn).get_columns(table)}
            if column not in cols_by_table[table]:
                conn.execute(text(
                    f"ALTER TABLE {table} ADD COLUMN {column} TEXT NOT NULL DEFAULT ''"))
                cols_by_table[table].add(column)
