# -*- coding: utf-8 -*-
"""配方 / 参数预设 / 抽卡会话服务。业务规则在这里，不接触 HTTP 对象。

v2：抽卡结果与会话快照写入关系表（draw_slots / draw_slot_tags /
draw_profiles / session_loras / session_recipes），不再存重复 JSON。
对外的 API 响应形状与 v1 保持一致，前端结果区与复现逻辑无需重写。
"""
from __future__ import annotations

import copy
import json
import random
import re
from typing import Any

from urllib.parse import quote

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import ROOT
from ..core import char_thumbs, recipes as recipe_core, semantics as sem_core, vocab as vocab_core
from ..core.pools import apply_filter_spec, build_prompt, draw_pull, pick_pools
from ..errors import BadRequestError, ConflictError, NotFoundError
from ..models import (Draw, DrawSession, DrawSlot, DrawSlotTag,
                      GenerationJob, JobSnapshot, Image, ImageAsset, Pool, Recipe,
                      SessionLora, SessionProfile, SessionRecipe,
                      SessionRecipeSlot, SlotExtra)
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


# ---------------- 参数预设（唯一真相在 backend/presets/gen_profiles.json） ----------------
# 这里只做薄封装：读路径全部走文件，写路径写文件后全量投影回库（外键锚点）。
# 具体存储、锁、原子写、投影逻辑都在 core/presets.py，别在本文件再造第二份真相。
from ..core import presets as preset_svc  # noqa: E402  就近导入，保持分区清晰


def profile_out(row: dict[str, Any], db: Session | None = None) -> dict:
    """文件里的预设已经是出参形状，clip/vae 平铺在同一层。db 参数保留兼容。"""
    return copy.deepcopy(row)


def list_profiles(db: Session) -> list[dict]:
    return preset_svc.load_profiles()


def ensure_default_projection(db: Session) -> int:
    """启动时从文件全量投影到库；预设本身永远以文件为准。"""
    return preset_svc.sync_projection(db)


def upsert_profile(db: Session, data: dict) -> dict:
    out = preset_svc.upsert(data)
    preset_svc.sync_projection(db)
    return out


def delete_profile(db: Session, profile_id: int) -> dict:
    # 引用检查在库上做（配方存在库里，文件不关心谁引用它）。
    used = db.scalar(select(func.count()).select_from(Recipe)
                     .where(Recipe.gen_profile_id == profile_id)) or 0
    if used:
        from ..errors import ConflictError
        row = preset_svc.get_profile(profile_id)
        label = row["name"] if row else f"#{profile_id}"
        raise ConflictError(f"预设「{label}」被 {used} 个配方引用，先去配方里换掉它再删")
    out = preset_svc.delete(profile_id)
    preset_svc.sync_projection(db)
    return out


def resolve_profile(db: Session, profile_id: int | None) -> dict:
    return preset_svc.resolve(profile_id)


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
        return preset_svc.resolve(None)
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
        is_free = bool(item.get("free"))
        locked_val = str(item.get("locked") or "")
        _set_slot_extra(db, "draw", slot.id,
                        group_key=str(item.get("group") or ""),
                        mode=str(item.get("mode") or ""),
                        free=locked_val if is_free else "",
                        pick=locked_val,
                        locked=bool(locked_val))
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
            if e.free and e.free != "False":
                item["free"] = True
        if s.empty:
            item["empty"] = True
            item["reason"] = s.reason
        out.setdefault(int(s.draw_id), []).append(item)
    return out


_ASSIST_CACHE: dict = {"loaded": False, "map": {}}


def _tag_assist_map() -> dict[str, str]:
    if _ASSIST_CACHE["loaded"]:
        return _ASSIST_CACHE["map"]
    p = ROOT / "wai_tag_assist.json"
    out: dict[str, str] = {}
    if p.is_file():
        try:
            raw = json.loads(p.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                for k, v in raw.items():
                    nk = re.sub(r"\s+", " ", str(k or "").replace("\\", "").strip().lower())
                    if nk and v:
                        out[nk] = str(v).strip()
        except Exception:
            out = {}
    _ASSIST_CACHE["loaded"] = True
    _ASSIST_CACHE["map"] = out
    return out


def _pool_kind_lookup(db: Session) -> dict[str, str]:
    out: dict[str, str] = {}
    for slug, name, kind in db.execute(select(Pool.slug, Pool.name, Pool.kind)).all():
        if kind:
            k_str = str(kind)
            out[k_str] = k_str
            if name:
                out[str(name)] = k_str
            if slug:
                out[str(slug)] = k_str
    return out


def enrich_draws(db: Session, draws: list[dict]) -> list[dict]:
    """为抽卡结果挂载双语译名、角色立绘、画师防崩档案与性别冲突预警（纯内存 O(1) 富化，不改库表）。"""
    if not draws:
        return draws
    pool_kinds = _pool_kind_lookup(db)
    assist = _tag_assist_map()
    for card in draws:
        detail = card.get("detail")
        if not isinstance(detail, list):
            continue
        count_str = ""
        for it in detail:
            if isinstance(it, dict) and it.get("slot") == "count_tags":
                tlist = it.get("tags") or []
                count_str = ", ".join(str(x) for x in tlist if x)
                break
        count_low = count_str.lower()
        only_female = ("girl" in count_low) and ("boy" not in count_low)
        only_male = ("boy" in count_low) and ("girl" not in count_low)
        card_conflicts: list[dict] = []
        for it in detail:
            if not isinstance(it, dict) or it.get("empty") or it.get("skipped"):
                continue
            slot_name = str(it.get("slot") or "")
            if slot_name in ("fixed_head", "fixed_tail", "template", "positive", "negative", "count_tags"):
                continue
            pool_name = str(it.get("pool") or "")
            kind = str(it.get("kind") or pool_kinds.get(pool_name) or pool_kinds.get(slot_name) or "")
            if kind and not it.get("kind"):
                it["kind"] = kind
            raw_tags = it.get("tags") or []
            tag_list = raw_tags if isinstance(raw_tags, list) else [str(raw_tags)]
            joined = ", ".join(str(x) for x in tag_list if x)
            label = str(it.get("label") or "").strip()
            # 1) 双语译名：优先已有中文 label，否则查 3.3 万本地 danbooru-cn 词表
            has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in label)
            if has_cjk:
                it["zh"] = label
            else:
                zh = vocab_core.lookup_zh(tag_list)
                if zh:
                    it["zh"] = zh
            # 2) 画师样图与深度研判档案 / 角色冷启动立绘
            if kind == "画师" or slot_name == "画师":
                cand = label or (tag_list[0] if tag_list else "")
                prof = sem_core.artist_profile(cand)
                if prof:
                    if prof.get("thumb_url"):
                        it["thumb_url"] = prof["thumb_url"]
                    it["artist_info"] = prof
                    if not it.get("zh") and (prof.get("alias_cn") or prof.get("genre")):
                        it["zh"] = " · ".join(x for x in (prof.get("alias_cn"), prof.get("genre")) if x)
            elif kind == "角色" or slot_name == "角色":
                if joined and char_thumbs.has_thumb(joined):
                    it["thumb_url"] = "/api/semantics/character-thumb?name=" + quote(joined, safe="")
                # 3) 角色性别与面板 count_tags 防撞车校验
                dropped = " ".join(str(x) for x in (it.get("dropped_count_tags") or [])).lower()
                hay = f"{joined} {dropped}".lower()
                assist_hit = ""
                for part in joined.split(","):
                    nk = re.sub(r"\s+", " ", part.replace("\\", "").strip().lower())
                    if nk in assist:
                        assist_hit = assist[nk]
                        break
                if assist_hit:
                    it["assist_tags"] = assist_hit
                is_male_char = bool(re.search(r"\b(?:\d*boys?|male(?:[ _]focus)?)\b", f"{hay} {assist_hit.lower()}"))
                is_female_char = bool(re.search(r"\b(?:\d*girls?|female(?:[ _]focus)?)\b", f"{hay} {assist_hit.lower()}"))
                if only_female and is_male_char and not is_female_char:
                    cf = {"expected_gender": "male", "current_count": count_str,
                          "role": label or joined, "assist_tags": assist_hit,
                          "message": f"抽中男性角色「{label or joined}」，与当前人数 {count_str} 冲突"}
                    it["conflict"] = cf
                    card_conflicts.append(cf)
                elif only_male and is_female_char and not is_male_char:
                    cf = {"expected_gender": "female", "current_count": count_str,
                          "role": label or joined, "assist_tags": assist_hit,
                          "message": f"抽中女性角色「{label or joined}」，与当前人数 {count_str} 冲突"}
                    it["conflict"] = cf
                    card_conflicts.append(cf)
        if card_conflicts:
            card["conflicts"] = card_conflicts
    return draws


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

    enrich_draws(db, rows)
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
    out = [{"id": d.id, "session_id": d.session_id, "idx": d.idx, "seed": d.seed,
            "prompt": d.prompt, "negative": d.negative,
            "detail": details.get(d.id, [])} for d in rows]
    return enrich_draws(db, out)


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
