# -*- coding: utf-8 -*-
"""生成参数预设的文件存储层——预设的唯一真相。

设计口径（B 方案）：
- backend/presets/gen_profiles.json 是预设的唯一真相，人工只维护这一个文件。
- 数据库 gen_profiles / profile_params 表降级为「投影」，仅为 recipes.gen_profile_id
  的外键提供一个锚点；任何读取路径都不再从表里读预设，全部走本模块。
- UI 编辑 → upsert() 原子写文件 → sync_projection() 全量重建投影表。
  启动时同样从文件全量投影，所以文件与库不可能长期分叉。

为什么还要投影表：recipes.gen_profile_id 有指向 gen_profiles.id 的外键，
SQLite 开了 foreign_keys=ON，直接删表会让配方写入时报外键错。保留表但
只由文件单向灌入，既满足外键，又不产生第二份需要人工维护的真相。

提示词（positive / negative）与 clip/vae 都是预设的一等字段，直接平铺在
JSON 里，不再借 profile_params 分包——那张表只在投影时写，读不依赖它。
"""
from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

from ..config import ROOT

PRESET_FILE = ROOT / "backend" / "presets" / "gen_profiles.json"

# 单进程内的写锁：FastAPI 同步端点跑在线程池，两个设置页同时保存不能互相覆盖。
_WRITE_LOCK = threading.RLock()

# 缺省值必须与 schemas.GenProfileIn / models.GenProfile 一致，否则缺字段的
# 手写预设会在 worker 侧变成空参数。这里的 dict 只用于补齐，不改文件原文。
_DEFAULTS: dict[str, Any] = {
    "checkpoint": "", "loras": [], "steps": 20, "cfg": 6.0,
    "sampler": "euler_ancestral", "scheduler": "normal",
    "width": 1024, "height": 1360, "positive": "",
    "negative": "worst quality, low quality", "workflow": "sdxl_minimal.json",
    "seed_policy": "draw_seed",
}


def preset_path() -> Path:
    """返回预设文件路径，允许环境变量覆盖（冒烟测试指向临时目录）。"""
    from ..config import get_settings
    return getattr(get_settings(), "presets_file", PRESET_FILE)


def _normalize(row: dict[str, Any]) -> dict[str, Any]:
    out = {**_DEFAULTS, **copy.deepcopy(row)}
    out["id"] = int(row["id"])
    out["name"] = str(row["name"]).strip()
    out["loras"] = list(out.get("loras") or [])
    for k in ("steps", "width", "height"):
        out[k] = int(out[k])
    out["cfg"] = float(out["cfg"])
    return out


def load_profiles() -> list[dict[str, Any]]:
    """读文件；文件不存在视为空配置（不自动造种子，种子已在文件里）。"""
    path = preset_path()
    if not path.is_file():
        return []
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, list):
        raise ValueError(f"预设文件顶层必须是数组: {path}")
    profiles = [_normalize(r) for r in data]
    ids = [p["id"] for p in profiles]
    if len(ids) != len(set(ids)):
        raise ValueError(f"预设文件存在重复 id: {path}")
    names = [p["name"] for p in profiles]
    if len(names) != len(set(names)):
        raise ValueError(f"预设文件存在重复名字: {path}")
    return sorted(profiles, key=lambda p: p["id"])


def _atomic_write(path: Path, profiles: list[dict[str, Any]]) -> None:
    """同目录临时文件 + os.replace：写入中途崩溃不会留下半截 JSON。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".presets-", suffix=".json",
                               dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(profiles, f, ensure_ascii=False, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def save_profiles(profiles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """全量覆盖文件（调用方须在锁内）。返回规范化后的列表。"""
    out = [_normalize(p) for p in profiles]
    _atomic_write(preset_path(), out)
    return out


def get_profile(profile_id: int | None) -> dict[str, Any] | None:
    if profile_id is None:
        return None
    return next((p for p in load_profiles() if p["id"] == int(profile_id)), None)


def first_profile() -> dict[str, Any]:
    profiles = load_profiles()
    if not profiles:
        raise RuntimeError(f"预设文件为空，至少需要一个预设: {preset_path()}")
    return profiles[0]


def resolve(profile_id: int | None) -> dict[str, Any]:
    """按 id 取预设；id 为空或已删除时回落到第一个（保证出图永远有参数）。"""
    return get_profile(profile_id) or first_profile()


def upsert(data: dict[str, Any]) -> dict[str, Any]:
    """新增或就地更新；带 id 优先按 id，无 id 按名字 upsert。

    partial update 语义：只覆盖调用方真正传过的字段，避免「只改一步数」把
    提示词/LoRA 洗掉（API 层 model_dump(exclude_unset=True) 已配合此语义）。
    """
    from ..errors import BadRequestError, ConflictError, NotFoundError

    name = str(data.get("name") or "").strip()
    if not name:
        raise BadRequestError("预设名不能为空")
    with _WRITE_LOCK:
        profiles = load_profiles()
        pid = data.get("id")
        row = next((p for p in profiles if p["id"] == pid), None) if pid else None
        if row is None:
            # 无 id：按名字找（同名=就地更新）；带 id 但找不到：报错而非静默新建。
            row = next((p for p in profiles if p["name"] == name), None)
            if row is None and pid:
                raise NotFoundError(f"预设 #{pid} 不存在")
        if row is None:
            new_id = max((p["id"] for p in profiles), default=0) + 1
            row = {**copy.deepcopy(_DEFAULTS), "id": new_id, "name": name}
            profiles.append(row)
        elif any(p["name"] == name and p["id"] != row["id"] for p in profiles):
            clash = next(p for p in profiles if p["name"] == name and p["id"] != row["id"])
            raise ConflictError(f"已有同名预设「{name}」(# {clash['id']})，换个名字")
        for key, value in data.items():
            if key in ("id", "name"):
                continue
            row[key] = copy.deepcopy(value)
        row["name"] = name
        saved = save_profiles(profiles)
        return next(p for p in saved if p["id"] == row["id"])


def delete(profile_id: int) -> dict[str, Any]:
    from ..errors import NotFoundError
    with _WRITE_LOCK:
        profiles = load_profiles()
        row = next((p for p in profiles if p["id"] == profile_id), None)
        if row is None:
            raise NotFoundError(f"预设 #{profile_id} 不存在")
        save_profiles([p for p in profiles if p["id"] != profile_id])
        return {"deleted": profile_id, "name": row["name"]}


def sync_projection(db) -> int:
    """把文件全量投影到 gen_profiles / profile_params，返回写入的预设数。

    先删投影表再从文件灌入：库里那些测试残留的预设（#1~#4）在切到文件后
    不再出现，避免「库里有、文件里没有」的两份真相。sqlite 的主键不带
    AUTOINCREMENT，删表后 rowid 会复用，但这里手写 id，不依赖自增。
    """
    from ..models import GenProfile, ProfileParam

    profiles = load_profiles()
    with _WRITE_LOCK:
        # 先清子表；recipes 的外键是 SET NULL，理论上不会阻止删父表，
        # 但配方若真引用了某个 id，投影后该 id 仍在，所以不会真的置空。
        db.query(ProfileParam).delete(synchronize_session=False)
        db.query(GenProfile).delete(synchronize_session=False)
        db.flush()
        for p in profiles:
            loras = json.dumps(p.get("loras") or [], ensure_ascii=False)
            db.add(GenProfile(
                id=p["id"], name=p["name"], checkpoint=p.get("checkpoint", ""),
                loras_json=loras, steps=p["steps"], cfg=p["cfg"],
                sampler=p["sampler"], scheduler=p["scheduler"],
                width=p["width"], height=p["height"],
                positive=p.get("positive", ""), negative=p.get("negative", ""),
                workflow=p["workflow"], seed_policy=p.get("seed_policy", "draw_seed")))
        db.flush()
        # clip/vae 按 workflow 分包写回（老 worker / Job 快照仍会读）。
        for p in profiles:
            wid = Path(str(p.get("workflow") or "sdxl")).stem
            for key in ("clip", "vae"):
                if key in p:
                    db.add(ProfileParam(
                        profile_id=p["id"], workflow_id=wid, key=key,
                        value_json=json.dumps(p[key], ensure_ascii=False)))
        db.commit()
    return len(profiles)
