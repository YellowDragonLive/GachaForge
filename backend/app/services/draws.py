# -*- coding: utf-8 -*-
"""配方 / 参数预设 / 抽卡会话服务。业务规则在这里，不接触 HTTP 对象。

v2：抽卡结果与会话快照写入关系表（draw_slots / draw_slot_tags /
draw_profiles / session_loras / session_recipes），不再存重复 JSON。
对外的 API 响应形状与 v1 保持一致，前端结果区与复现逻辑无需重写。
"""
from __future__ import annotations

import copy
from pathlib import Path
import json
import random
import re
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..core import recipes as recipe_core
from ..core.pools import apply_filter_spec, build_prompt, draw_pull, pick_pools
from ..errors import BadRequestError, ConflictError, NotFoundError
from ..models import (Draw, DrawSession, DrawSlot, DrawSlotTag, GenProfile,
                      GenerationJob, JobSnapshot, Image, ImageAsset, Pool, Recipe,
                      SessionLora, SessionProfile, SessionRecipe,
                      SessionRecipeSlot, ProfileParam, SlotExtra)
from . import pools as pool_svc
from . import facets as facet_svc

# ---------------- 配方 ----------------

def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _set_slot_extra(db: Session, slot_kind: str, slot_id: int, **fields) -> None:
    """幂等写 slot_extras：先清同 key 旧行再插。

    slot_id 是别的主表的自增主键，不是外键、无级联；清库脚本曾只清主表，
    留下大量孤儿行。SQLite 主键不带 AUTOINCREMENT 时 rowid 会复用，新 slot
    拿到相同 id 就会撞 uq_slot_extra(slot_kind, slot_id) 让建会话直接 500。
    这里以「这个槽位现在的值」为准覆盖，库里有没有残留都不影响。
    """
    db.query(SlotExtra).filter(
        SlotExtra.slot_kind == slot_kind, SlotExtra.slot_id == slot_id).delete(
            synchronize_session=False)
    db.add(SlotExtra(slot_kind=slot_kind, slot_id=slot_id, **fields))


def recipe_out(row: Recipe) -> dict:
    return {"id": row.id, "name": row.name,
            "definition": json.loads(row.definition_json or "{}"),
            "gen_profile_id": row.gen_profile_id, "version": row.version,
            "is_builtin": row.is_builtin}


def list_recipes(db: Session) -> list[dict]:
    return [recipe_out(r) for r in db.scalars(select(Recipe).order_by(Recipe.id)).all()]


def get_recipe(db: Session, recipe_id: int) -> Recipe:
    r = db.get(Recipe, recipe_id)
    if not r:
        raise NotFoundError(f"配方不存在: id={recipe_id}")
    return r


def upsert_recipe(db: Session, data: dict, *, recipe_id: int | None = None) -> dict:
    name = data["name"].strip()
    existing = db.scalar(select(Recipe).where(Recipe.name == name))
    if existing and existing.id != recipe_id:
        raise ConflictError(f"配方名已存在: {name}")
    definition = data.get("definition") or {}
    if recipe_id:
        row = get_recipe(db, recipe_id)
        row.name = name
        row.definition_json = _dump(definition)
        row.gen_profile_id = data.get("gen_profile_id")
        row.version += 1
    else:
        row = Recipe(name=name, definition_json=_dump(definition),
                     gen_profile_id=data.get("gen_profile_id"),
                     is_builtin=bool(data.get("is_builtin", False)))
        db.add(row)
    db.commit()
    db.refresh(row)
    return recipe_out(row)


def delete_recipe(db: Session, recipe_id: int) -> None:
    db.delete(get_recipe(db, recipe_id))
    db.commit()


# ---------------- 参数预设 ----------------

DEFAULT_PROFILE = {
    "name": "默认 SDXL", "checkpoint": "", "loras": [], "steps": 20, "cfg": 6.0,
    "sampler": "euler_ancestral", "scheduler": "normal", "width": 1024,
    "height": 1360, "positive": "", "negative": "worst quality, low quality",
    "workflow": "sdxl_minimal.json",
}

# See-through / 2.5D 绑骨的输入立绘约束（用户 2026-11-21 给的硬要求原文）。
# 两个字段都是预设的一等字段，设置页和调参抽屉都能改；这里只是新库种子。
SEETHROUGH_PROMPT = (
    "solo, 1girl, upper body, facing viewer, looking at viewer, standing straight, "
    "arms slightly away from body, open hands, simple white background, "
    "clean anime lineart, cel shading, clear neckline, neutral expression"
)
SEETHROUGH_NEGATIVE = (
    "complex background, chair, desk, holding object, hands on face, crossed arms, "
    "hair covering eyes, hair over neck, heavy shadow, depth of field, "
    "motion blur, extreme angle, multiple views"
)

# 三套 base 预设，覆盖所有已注册 workflow。按名字幂等创建（不覆盖已有同名预设）。
# extras 里的 key/value 会写入 profile_params 表，不改主表结构。
BASE_PROFILES: list[dict[str, Any]] = [
    DEFAULT_PROFILE,
    {
        # Turbo 组合：10 步 + CFG 1.0 + turbo LoRA 必须成套。缺 LoRA 或把 CFG 抬到
        # 4.5（那是 Base 模式的取值），10 步的 latent 根本没收敛，CFG 再放大就成色块。
        "name": "默认 Anima", "checkpoint": "", "steps": 10, "cfg": 1.0,
        "loras": [{"name": "anima-turbo-lora-v0.2.safetensors", "weight": 1.0}],
        "sampler": "euler", "scheduler": "normal", "width": 1024,
        "height": 1344, "positive": "", "negative": "worst quality, low quality",
        "workflow": "anima.json",
        "extras": {"clip": "qwen_3_06b_base.safetensors",
                   "vae": "qwen_image_vae.safetensors"},
    },
    {
        "name": "默认 MOSS", "checkpoint": "", "loras": [], "steps": 8, "cfg": 1.0,
        "sampler": "euler", "scheduler": "simple", "width": 768,
        "height": 768, "positive": "", "negative": "",
        "workflow": "moss.json",
        "extras": {"clip": "qwen3.5_9b_w4a8_gptq.safetensors",
                   "vae": "flux2-vae_small.safetensors"},
    },
    {
        # 1:1 正方画布 + 胸像 + 双臂离身 + 纯白背景：See-through / rig-c/parts
        # 的输入硬要求。用 SDXL 而不是 8/10 步蒸馏模型：CFG=1 时 negative 完全
        # 不起作用，而这个预设的一半约束就写在 negative 里。
        "name": "See-through 立绘 Base",
        "checkpoint": "", "loras": [], "steps": 20, "cfg": 6.0,
        "sampler": "euler_ancestral", "scheduler": "normal",
        "width": 1024, "height": 1024,
        "positive": SEETHROUGH_PROMPT, "negative": SEETHROUGH_NEGATIVE,
        "workflow": "sdxl_minimal.json",
    },
]


def profile_out(row: GenProfile, db: Session | None = None) -> dict:
    out = {"id": row.id, "name": row.name, "checkpoint": row.checkpoint,
           "loras": json.loads(row.loras_json or "[]"), "steps": row.steps,
           "cfg": row.cfg, "sampler": row.sampler, "scheduler": row.scheduler,
           "width": row.width, "height": row.height,
           "positive": getattr(row, "positive", "") or "",
           "negative": row.negative, "workflow": row.workflow}
    # 模型族专有参数（clip/vae 等）按 workflow 分包，平铺回出参供前端编辑。
    if db is not None:
        for pp in db.scalars(select(ProfileParam).where(
                ProfileParam.profile_id == row.id)).all():
            try:
                out[pp.key] = json.loads(pp.value_json)
            except Exception:
                pass
    return out


def list_profiles(db: Session) -> list[dict]:
    return [profile_out(r, db) for r in db.scalars(select(GenProfile).order_by(GenProfile.id)).all()]


def ensure_default_profile(db: Session) -> GenProfile:
    """确保三套 base 预设存在（幂等，按名字判重）。返回第一条供 fallback。"""
    first: GenProfile | None = None
    for tmpl in BASE_PROFILES:
        row = db.scalar(select(GenProfile).where(GenProfile.name == tmpl["name"]))
        if row is None:
            fields = {k: v for k, v in tmpl.items() if k not in ("loras", "extras")}
            # loras 以前被硬编码成 "[]"，模板里写了也白写；Turbo 预设靠它带 turbo LoRA。
            row = GenProfile(**fields, loras_json=_dump(tmpl.get("loras") or []))
            db.add(row)
            db.flush()
            # 模型族专有参数写入 profile_params（clip/vae 等）
            extras = tmpl.get("extras") or {}
            wid = Path(str(tmpl.get("workflow") or "sdxl")).stem
            for key, value in extras.items():
                db.add(ProfileParam(
                    profile_id=row.id, workflow_id=wid,
                    key=key, value_json=_dump(value)))
            db.commit()
            db.refresh(row)
        if first is None:
            first = row
    return first  # type: ignore[return-value]


def upsert_profile(db: Session, data: dict) -> dict:
    name = str(data["name"]).strip()
    if not name:
        raise BadRequestError("预设名不能为空")
    row = db.get(GenProfile, data["id"]) if data.get("id") else None
    if row is None:
        # 无 id：按名字找（同名=就地更新）；带 id 但找不到：报错而不是静默新建
        row = db.scalar(select(GenProfile).where(GenProfile.name == name))
        if row is None and data.get("id"):
            raise NotFoundError(f"预设 #{data['id']} 不存在")
    if row is None:
        row = GenProfile(name=name)
        db.add(row)
    elif data.get("id") is None or row.id == data["id"]:
        clash = db.scalar(select(GenProfile).where(
            GenProfile.name == name, GenProfile.id != row.id))
        if clash:
            raise ConflictError(f"已有同名预设「{name}」(# {clash.id})，换个名字")
    row.name = name
    for key in ("checkpoint", "steps", "cfg", "sampler", "scheduler", "width",
                "height", "positive", "negative", "workflow"):
        if key in data:
            setattr(row, key, data[key])
    # partial update 语义：没传 loras 就别写，别把已有 LoRA 洗掉。
    # 新建时 ORM 默认 loras_json="[]"，所以不传也安全。
    if "loras" in data:
        row.loras_json = _dump(data.get("loras") or [])
    db.flush()
    # 模型族专有参数（clip/vae 等）：按当前 workflow 分包存，不动主表结构。
    wid = Path(str(row.workflow or "sdxl")).stem
    for key in ("clip", "vae"):
        if key in data:
            existing = db.scalar(select(ProfileParam).where(
                ProfileParam.profile_id == row.id,
                ProfileParam.workflow_id == wid, ProfileParam.key == key))
            if existing is None:
                existing = ProfileParam(profile_id=row.id, workflow_id=wid, key=key)
                db.add(existing)
            existing.value_json = _dump(data[key])
    db.commit()
    db.refresh(row)
    return profile_out(row, db)


def delete_profile(db: Session, profile_id: int) -> dict:
    row = db.get(GenProfile, profile_id)
    if row is None:
        raise NotFoundError(f"预设 #{profile_id} 不存在")
    used = db.scalar(select(func.count()).select_from(Recipe)
                     .where(Recipe.gen_profile_id == profile_id)) or 0
    if used:
        raise ConflictError(
            f"预设「{row.name}」被 {used} 个配方引用，先去配方里换掉它再删")
    name = row.name
    db.delete(row)
    db.commit()
    return {"deleted": profile_id, "name": name}


def resolve_profile(db: Session, profile_id: int | None) -> dict:
    row = db.get(GenProfile, profile_id) if profile_id else None
    if row is None:
        row = ensure_default_profile(db)
    return profile_out(row, db)


# ---------------- 会话快照（关系表） ----------------

def _write_profile_snapshot(db: Session, session_id: int, profile: dict,
                            recipe_name: str = "", recipe_def: dict | None = None) -> None:
    p = SessionProfile(
        session_id=session_id, name=str(profile.get("name") or ""),
        checkpoint=str(profile.get("checkpoint") or ""),
        steps=int(profile.get("steps") or 20), cfg=float(profile.get("cfg") or 6.0),
        sampler=str(profile.get("sampler") or ""),
        scheduler=str(profile.get("scheduler") or ""),
        width=int(profile.get("width") or 1024),
        height=int(profile.get("height") or 1360),
        positive=str(profile.get("positive") or ""),
        negative=str(profile.get("negative") or ""),
        workflow=str(profile.get("workflow") or "sdxl_minimal.json"),
        seed_policy=str(profile.get("seed_policy") or "draw_seed"))
    db.add(p)
    db.flush()
    for i, lora in enumerate(profile.get("loras") or []):
        if isinstance(lora, dict):
            db.add(SessionLora(profile_id=p.id, idx=i,
                               name=str(lora.get("name") or ""),
                               weight=float(lora.get("weight") or 1.0)))
    definition = recipe_def or {}
    r = SessionRecipe(session_id=session_id, name=recipe_name,
                      fixed_head=str(definition.get("fixed_head") or ""),
                      fixed_tail=str(definition.get("fixed_tail") or ""),
                      template=str(definition.get("template") or ""))
    db.add(r)
    db.flush()
    for i, slot in enumerate(definition.get("slots") or []):
        if not isinstance(slot, dict):
            continue
        sr_slot = SessionRecipeSlot(
            recipe_snapshot_id=r.id, idx=i, pool=str(slot.get("pool") or ""),
            count=int(slot.get("count") or 1),
            weight=float(slot.get("weight") or 1.0),
            filter=str(slot.get("filter") or ""),
            template=str(slot.get("template") or ""))
        db.add(sr_slot)
        db.flush()
        # 意群/三态/手填值进关系表：快照才真的可复现（原来只在 definition_json）
        _set_slot_extra(db, "session_recipe", sr_slot.id,
                        group_key=str(slot.get("group") or ""),
                        mode=str(slot.get("mode") or "random"),
                        free=str(slot.get("free") or ""),
                        pick=str(slot.get("pick") or ""),
                        locked=bool(slot.get("free") or slot.get("pick")))


def session_profile_dict(db: Session, session_id: int) -> dict:
    """给生成 Worker 用：从关系表还原成 build_workflow 需要的字典。"""
    p = db.scalar(select(SessionProfile).where(SessionProfile.session_id == session_id))
    if p is None:
        return dict(DEFAULT_PROFILE)
    loras = db.scalars(select(SessionLora).where(SessionLora.profile_id == p.id)
                       .order_by(SessionLora.idx)).all()
    return {"name": p.name, "checkpoint": p.checkpoint,
            "loras": [{"name": x.name, "weight": x.weight} for x in loras],
            "steps": p.steps, "cfg": p.cfg, "sampler": p.sampler,
            "scheduler": p.scheduler, "width": p.width, "height": p.height,
            "positive": getattr(p, "positive", "") or "",
            "negative": p.negative, "workflow": p.workflow}


def session_recipe_dict(db: Session, session_id: int) -> dict:
    r = db.scalar(select(SessionRecipe).where(SessionRecipe.session_id == session_id))
    if r is None:
        return {}
    slots = db.scalars(select(SessionRecipeSlot)
                       .where(SessionRecipeSlot.recipe_snapshot_id == r.id)
                       .order_by(SessionRecipeSlot.idx)).all()
    # 快照可能没有槽位（老会话 / 只存了 fixed_head 的配方）。空槽位列表不能当成
    # 空的 where 条件传给 SQLAlchemy —— 那会抛 "got []"，把整个会话接口打成 500。
    extras: dict[int, SlotExtra] = {}
    if slots:
        slot_ids = [s.id for s in slots]
        extras = {e.slot_id: e for e in db.scalars(
            select(SlotExtra).where(SlotExtra.slot_kind == "session_recipe",
                                    SlotExtra.slot_id.in_(slot_ids))).all()}
    out_slots = []
    for s in slots:
        d = {"pool": s.pool, "count": s.count, "weight": s.weight,
             "filter": s.filter, "template": s.template}
        e = extras.get(s.id)
        if e:
            d.update({"group": e.group_key, "mode": e.mode, "free": e.free,
                      "pick": e.pick})
        out_slots.append(d)
    return {"name": r.name, "fixed_head": r.fixed_head,
            "fixed_tail": r.fixed_tail, "template": r.template,
            "slots": out_slots}


def _write_detail(db: Session, draw_id: int, detail: list[dict]) -> None:
    for i, item in enumerate(detail or []):
        if not isinstance(item, dict):
            continue
        slot = DrawSlot(draw_id=draw_id, idx=i,
                        slot=str(item.get("slot") or item.get("friendly") or "条目"),
                        pool=str(item.get("pool") or ""),
                        label=str(item.get("label") or ""),
                        empty=bool(item.get("empty")),
                        reason=str(item.get("reason") or ""))
        db.add(slot)
        db.flush()
        _set_slot_extra(db, "draw", slot.id,
                        group_key=str(item.get("group") or ""),
                        mode=str(item.get("mode") or ""),
                        free=str(item.get("free") or ""),
                        pick=str(item.get("locked") or ""),
                        locked=bool(item.get("locked")))
        raw = item.get("tags")
        tags = raw if isinstance(raw, list) else ([raw] if raw else [])
        for j, tag in enumerate(tags):
            if tag is None or str(tag) == "":
                continue
            db.add(DrawSlotTag(slot_id=slot.id, idx=j, tag=str(tag)))


def detail_for_draws(db: Session, draw_ids: list[int]) -> dict[int, list[dict]]:
    """一次查询组装 detail，避免 N+1；输出仍是 v1 的 {slot,pool,label,tags} 契约。"""
    out: dict[int, list[dict]] = {int(i): [] for i in draw_ids}
    if not draw_ids:
        return out
    slots = db.scalars(select(DrawSlot).where(DrawSlot.draw_id.in_(draw_ids))
                       .order_by(DrawSlot.draw_id, DrawSlot.idx)).all()
    by_slot: dict[int, list[str]] = {}
    # ids 必须无条件先算：只在 if slots 里赋值时，空 slots 会让下面 extras 直接 NameError
    ids = [s.id for s in slots]
    if ids:
        for slot_id, tag in db.execute(
                select(DrawSlotTag.slot_id, DrawSlotTag.tag)
                .where(DrawSlotTag.slot_id.in_(ids))
                .order_by(DrawSlotTag.slot_id, DrawSlotTag.idx)).all():
            by_slot.setdefault(int(slot_id), []).append(str(tag))
    extras: dict[int, SlotExtra] = {}
    if ids:
        extras = {e.slot_id: e for e in db.scalars(
            select(SlotExtra).where(SlotExtra.slot_kind == "draw",
                                    SlotExtra.slot_id.in_(ids))).all()}
    for s in slots:
        item = {"slot": s.slot, "pool": s.pool, "label": s.label,
                "tags": by_slot.get(s.id, [])}
        e = extras.get(s.id)
        if e:
            if e.group_key:
                item["group"] = e.group_key
            if e.locked:
                item["locked"] = e.pick
                item["mode"] = e.mode
        if s.empty:
            item["empty"] = True
            item["reason"] = s.reason
        out.setdefault(int(s.draw_id), []).append(item)
    return out


# ---------------- 抽卡 ----------------

def _auto_slots_for_filter(recipe_def: dict, filter_spec: str,
                           all_pools: list) -> tuple[list[str], dict]:
    """给「点选了但配方没有对应槽位」的 `池:tag` 条件补一个槽位。

    filter_spec 原本只用于筛池（apply_filter_spec）：配方不抽这个池时，
    条件等于白选——用户点「画师:bowalia」，画师池被筛过了，但配方槽位里
    根本没有画师，prompt 里一个画师 tag 都不会出现，也没有任何提示。

    这里为这类条件补一个一次性槽位（count=1、filter=tag），让所选 tag
    真正写进 prompt。改的是本次执行用的副本，并会如实写进会话快照，
    所以同 seed 复现结果一致；数据库里的配方本身不动。
    """
    if not recipe_def or not filter_spec:
        return [], recipe_def
    out = copy.deepcopy(recipe_def)
    slots = list(out.get("slots") or [])
    # 只用池名比对，避免 friendly 默认值「条目」把不相干的池误判成已覆盖
    covered: set[str] = set()
    for slot in slots:
        key = str(slot.get("pool") or "").strip()
        if key:
            covered.update(p.name for p in recipe_core.resolve_pools(key, all_pools))
    added: list[str] = []
    for part in str(filter_spec).split(","):
        part = part.strip()
        if ":" not in part and "：" not in part:
            continue          # 裸关键字是全局筛选，不补槽位
        pk, val = re.split(r"[:：]", part, maxsplit=1)
        pk, val = pk.strip(), val.strip()
        if not pk or not val:
            continue
        targets = recipe_core.resolve_pools(pk, all_pools)
        if not targets:
            continue          # 池不存在：保持原有筛选语义，由告警说明
        names = {p.name for p in targets}
        if names & covered:
            continue          # 配方已有对应槽位，原有筛选语义即可生效
        slots.append({"pool": pk, "count": 1, "weight": 1.0, "filter": val})
        covered.update(names)
        added.append(f"{pk}:{val}")
    if added:
        out["slots"] = slots
    return added, out


def create_session(db: Session, params: dict) -> dict:
    """一次抽卡 = 关系化快照 + N 条 Draw（可复现）。"""
    recipe_def: dict = {}
    recipe_name = ""
    recipe_id = params.get("recipe_id")
    if recipe_id:
        row = get_recipe(db, recipe_id)
        recipe_def = json.loads(row.definition_json or "{}")
        recipe_name = row.name
        profile_id = params.get("gen_profile_id") or row.gen_profile_id
    else:
        recipe_def = params.get("definition") or {}
        profile_id = params.get("gen_profile_id")
    profile = resolve_profile(db, profile_id)
    filter_spec = str(params.get("filter") or "").strip()

    # 会话级表单过滤优先于配方槽位里写死的 filter：两层做 AND 时，
    # 用户填「角色:asuna」会被槽位残留的 filter:fate 全部筛掉，且极难自查。
    # 这里只改本次执行用的副本（快照如实记录被覆盖后的定义），不改数据库里的配方。
    overridden_filters: list[str] = []
    if recipe_def and filter_spec:
        recipe_def = copy.deepcopy(recipe_def)
        for slot in recipe_def.get("slots") or []:
            if str(slot.get("filter") or "").strip():
                overridden_filters.append(f"{slot.get('pool')}={slot['filter']}")
                slot["filter"] = ""

    # 池内切片：`{池名: [切片 slug]}`。命中时只在该子集里抽，不传 = 整个池，
    # 所以老客户端与老配方行为完全不变。跨组 AND、组内 OR（见 services/facets）。
    raw_facets = params.get("facets") or {}
    facet_slugs = {}
    if isinstance(raw_facets, dict) and raw_facets:
        facet_slugs = facet_svc.facets_for_pools(db, raw_facets)

    all_pools = pool_svc.pools_for_draw(db, params.get("pool_slugs") or None,
                                        facets=facet_slugs or None)
    if not all_pools:
        raise ConflictError("没有可用的卡池，请先在「卡池管理」导入或启用卡池")
    raw_selected = pick_pools(all_pools, params.get("pool_slugs") or "")
    selected = apply_filter_spec(raw_selected, filter_spec)
    if not selected:
        raise ConflictError("过滤后没有任何可用条目")
    removed_pools = len(raw_selected) - len(selected)

    # 点选的 `池:tag` 在配方里没有对应槽位时，自动补一个，别让条件白选。
    auto_slots: list[str] = []
    if recipe_def and filter_spec:
        auto_slots, recipe_def = _auto_slots_for_filter(
            recipe_def, filter_spec, all_pools)

    seed = params.get("seed")
    pulls = int(params.get("pulls", 3))
    count = int(params.get("count", 1))
    rng = random.Random(seed)
    used_hist: dict = {}
    # 预设级正/负提示词：会话里保留一份文本与明细，方便结果卡逐项核对；
    # 真正送进 ComfyUI 的文本在 submit_jobs 时按「当时选中的预设」重新拼，
    # 这样改了预设再 force 重跑会生效，不会一直吃抽卡瞬间的旧快照。
    positive = recipe_core.strip_weights(str(profile.get("positive") or "").strip())
    negative = recipe_core.strip_weights(str(profile.get("negative") or "").strip())
    cards: list[dict] = []
    for i in range(pulls):
        if recipe_def:
            drawn = recipe_core.run_recipe(recipe_def, selected, rng)
            prompt, detail = drawn["prompt"], drawn["detail"]
        else:
            card = draw_pull(rng, selected, count, bool(params.get("no_repeat")),
                             used_hist, all_pools=all_pools)
            prompt = build_prompt(card)
            # 统一 detail 契约：无论是否用配方，每个槽位都是
            # {slot, pool, label, tags: list[str]}。
            # 全池随机时 PoolItem.tags 常为空，真正抽到的是 label；
            # 写进 tags 才能让结果区 chip 与关系表概念索引都拿到内容。
            detail = [
                {"slot": it.get("friendly") or it.get("pool") or "条目",
                 "pool": it.get("pool") or "",
                 "label": it.get("label") or "",
                 "tags": ([str(it["tags"])] if it.get("tags")
                          else ([str(it["label"])] if it.get("label") else []))}
                for it in card
            ]
            # build_prompt 已经把 prompt 里的超重权重剥了，明细必须同步剥
            # （否则装配区显示的 tags 与真正送进 ComfyUI 的不一致）
            recipe_core.strip_detail_weights(detail)
        # 提示词前缀不烘进 draw.prompt，留给生成时套用；这里只把来源写进明细，
        # 结果卡能看出「这一抽按哪个预设的正/负词生成」，又不污染底层抽卡文本。
        if positive:
            detail = [{"slot": "positive", "tags": [positive]}] + detail
        if negative:
            detail = [{"slot": "negative", "tags": [negative]}] + detail
        cards.append({"idx": i + 1,
                      "seed": (int(seed) + i) if seed is not None else None,
                      "prompt": prompt, "negative": negative, "detail": detail})

    session = DrawSession(recipe_id=recipe_id, seed=seed, pulls=pulls, count=count,
                          workflow_version=profile.get("workflow", "sdxl_minimal.json"))
    db.add(session)
    db.flush()
    _write_profile_snapshot(db, session.id, profile, recipe_name, recipe_def)
    rows = []
    for c in cards:
        row = Draw(session_id=session.id, idx=c["idx"], seed=c["seed"],
                   prompt=c["prompt"], negative=c["negative"])
        db.add(row)
        db.flush()
        _write_detail(db, row.id, c["detail"])
        rows.append({"id": row.id, **c})
    db.commit()

    # 裸关键字会作用于全部卡池，配方槽位因此静默变空是历史故障的根因。
    empty_slots = sorted({str(x["slot"]) for c in cards
                          for x in c["detail"] if x.get("empty")})
    bare_kws = [p.strip() for p in filter_spec.split(",")
                if p.strip() and ":" not in p and "：" not in p]
    warnings: list[str] = []
    if bare_kws and recipe_def:
        warnings.append(
            f"「按池过滤」里的裸关键字 {'、'.join(bare_kws)} 会作用于全部卡池："
            f"本次移除了 {removed_pools} 个无匹配条目的池，配方槽位可能因此变空。"
            "只想筛某个池请写「角色:fate」，或留空让配方槽位自己的 filter 生效。")
    if overridden_filters:
        warnings.append(
            f"表单过滤 '{filter_spec}' 本次优先，已临时覆盖配方槽位自带的 filter"
            f"（{'、'.join(overridden_filters)}）；想按槽位 filter 抽请把表单留空。")
    if auto_slots:
        warnings.append(
            f"「{'、'.join(auto_slots)}」在当前配方里没有对应槽位；"
            f"已自动补入 {len(auto_slots)} 个槽位，所选 tag 会写进 prompt。"
            "想固定下来可在「配方编辑器」里给配方加上这些槽位。")
    if empty_slots:
        warnings.append("本次没有抽到内容的槽位：" + "、".join(empty_slots) +
                        "（原因见卡片里的 ⚠ 标记）")

    return {"session_id": session.id, "seed": seed, "recipe": recipe_def,
            "profile": profile, "pool_count": len(selected),
            "filter": filter_spec, "warnings": warnings, "draws": rows}


def get_session(db: Session, session_id: int) -> dict:
    s = db.get(DrawSession, session_id)
    if not s:
        raise NotFoundError(f"抽卡会话不存在: id={session_id}")
    r = session_recipe_dict(db, session_id)
    # v1 的 recipe_snapshot 不含 name 字段，组装时去掉，保持响应兼容
    recipe_snapshot = {k: v for k, v in r.items() if k != "name"}
    return {"id": s.id, "recipe_id": s.recipe_id,
            "recipe_snapshot": recipe_snapshot,
            "profile_snapshot": session_profile_dict(db, session_id),
            "seed": s.seed, "pulls": s.pulls, "count": s.count,
            "workflow_version": s.workflow_version,
            "created_at": s.created_at.isoformat(timespec="seconds")}


def list_draws(db: Session, *, session_id: int | None = None,
               limit: int = 200) -> list[dict]:
    stmt = select(Draw).order_by(Draw.id.desc()).limit(min(500, limit))
    if session_id:
        stmt = stmt.where(Draw.session_id == session_id).order_by(Draw.idx)
    rows = db.scalars(stmt).all()
    details = detail_for_draws(db, [d.id for d in rows])
    return [{"id": d.id, "session_id": d.session_id, "idx": d.idx, "seed": d.seed,
             "prompt": d.prompt, "negative": d.negative,
             "detail": details.get(d.id, [])} for d in rows]


def draw_states(db: Session, draw_ids: list[int]) -> list[dict]:
    """按 draw_id 批量取「最新任务 + 已出图片」，供结果卡片内联状态与缩略图。

    抽 3~8 张时前端只打一个请求，而不是每张卡各查任务和图片两个接口。
    一个 draw 可能被重跑多次：任务取最新一条，图片按时间倒序全部带回（前端取首张当封面）。
    """
    ids: list[int] = []
    for raw in draw_ids[:200]:
        try:
            did = int(raw)
        except (TypeError, ValueError):
            continue
        if did > 0 and did not in ids:
            ids.append(did)
    if not ids:
        return []

    from .generation import job_out   # generation 反向依赖本模块，延迟导入避免循环

    jobs = db.scalars(
        select(GenerationJob).where(GenerationJob.draw_id.in_(ids))
        .order_by(GenerationJob.id.desc())).all()
    latest: dict[int, GenerationJob] = {}
    for job in jobs:
        latest.setdefault(job.draw_id, job)

    # 每张卡「这次生成真正用的」完整提示词（含预设正/负前缀），从该 draw 最新
    # Job 的快照取。draw.prompt 只是抽卡原文，不含预设前缀——结果卡若只显示原文，
    # 用户会以为正向词没进去。没有 Job（还没生成）时前端继续用抽卡原文。
    snapshots: dict[int, JobSnapshot] = {}
    if latest:
        jids = [j.id for j in latest.values()]
        for snap in db.scalars(select(JobSnapshot).where(JobSnapshot.job_id.in_(jids))).all():
            snapshots[snap.job_id] = snap

    rows = db.execute(
        select(Image, ImageAsset)
        .join(ImageAsset, ImageAsset.image_id == Image.id)
        .where(ImageAsset.draw_id.in_(ids), Image.status == "active")
        .order_by(Image.id.desc())).all()
    images: dict[int, list[dict]] = {}
    for img, asset in rows:
        images.setdefault(asset.draw_id, []).append({
            "id": img.id, "width": img.width, "height": img.height,
            "rating": img.rating, "favorite": bool(img.favorite),
        })

    def gen_prompt(draw_id: int) -> dict:
        job = latest.get(draw_id)
        snap = snapshots.get(job.id) if job else None
        if not snap:
            return {}
        return {"gen_prompt": snap.prompt, "gen_negative": snap.negative}

    return [{"draw_id": did,
             "job": job_out(latest[did]) if did in latest else None,
             "images": images.get(did, []),
             **gen_prompt(did)} for did in ids]


def preview_recipe(db: Session, definition: dict, *, pulls: int = 3,
                   seed: int | None = None) -> list[dict]:
    pools = pool_svc.pools_for_draw(db)
    rng = random.Random(seed)
    return [recipe_core.run_recipe(definition, pools, rng) for _ in range(pulls)]
