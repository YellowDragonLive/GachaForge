# -*- coding: utf-8 -*-
"""配方执行引擎（迁移自 gacha_combo.py）：槽位 + __池__ 模板 → 完整 prompt。"""
from __future__ import annotations

import fnmatch
import re
from typing import Any

from .pools import PoolData, apply_filter_spec
from .weights import strip_weights

TOKEN_RE = re.compile(r"__([\w./\-*]+?)(?:#(\d+))?(~)?__")

# 人数类 tag：Danbooru 的 1girl / 2boys / multiple girls / solo / no humans …
# 它们把「几个人」焊死在角色条目里，多人同框时会互相打架（1girl + 1girl = 还是一个人）。
# 装配面板自己算人数，所以抽到这些 tag 一律剥掉，改由 count_tags 统一注入。
COUNT_TAG_RE = re.compile(
    r"^(?:(?:\d+\+?|multiple|no)\s*(?:girl|boy|other|human)s?|solo(?:\s+focus)?)$",
    re.IGNORECASE)


def strip_count_tags(tags: list[str]) -> tuple[list[str], list[str]]:
    """剥掉人数类 tag，返回 (剩下的, 被剥掉的)，便于在明细里留痕。

    条目有两种存法，必须都认：
      ① 整项就是人数 tag：`1girl`
      ② 整串当一个 tag 存：`1boy, alban knox, nijisanji` —— 池子是整句导入的，
         实测全库 8325 条走这条，只有 47 条是 ①。原来只认 ①，等于这条规则
         基本没生效：面板写着 `1girl`，prompt 里却并着 `1boy`，出图直接变男性。
    剥完按原顺序 join 回去，不改变条目在 prompt 里的位置。
    """
    kept: list[str] = []
    removed: list[str] = []
    for t in tags:
        key = str(t).strip()
        if not key:
            continue
        if COUNT_TAG_RE.match(key):
            removed.append(key)
            continue
        if "," in key:
            left: list[str] = []
            for part in key.split(","):
                p = part.strip()
                if not p:
                    continue
                if COUNT_TAG_RE.match(p):
                    removed.append(p)
                else:
                    left.append(p)
            if left:
                kept.append(", ".join(left))
            continue
        kept.append(key)
    return kept, removed


def pick_entry(pools: list[PoolData], want: str) -> tuple[Any, PoolData] | None:
    """锁定到具体条目并返回 (条目, 所属池)，保留中文 label 与池来源。"""
    want = (want or "").strip().lower()
    if not want or not pools:
        return None
    for p in pools:
        for it in p.items:
            if (it.label or "").strip().lower() == want:
                return it, p
    for p in pools:
        for it in p.items:
            if want in (it.label or "").lower():
                return it, p
    return None


def pick_tags(pools: list[PoolData], want: str) -> list[str] | None:
    """锁定到具体条目：先按 label 精确匹配，再退化为包含匹配。

    返回该条目的全部 tag（角色条目常是「artoria pendragon (fate), fate (series)」
    这种多 tag 形式，要拆开才能和随机抽取的结果同构处理）；找不到返回 None。
    """
    hit = pick_entry(pools, want)
    if hit is None:
        return None
    it, _ = hit
    return [t.strip() for t in str(it.tags or "").split(",") if t.strip()]


def resolve_pools(spec: str, all_pools: list[PoolData]) -> list[PoolData]:
    """池规格 → 池列表：精确名 → glob → 类别/顶层目录 → 子串。"""
    spec = (spec or "").strip()
    if not spec:
        return []
    hit = [p for p in all_pools if p.name == spec]
    if hit:
        return hit
    hit = [p for p in all_pools if fnmatch.fnmatch(p.name, spec)]
    if hit:
        return hit
    return [p for p in all_pools
            if p.friendly == spec or p.name.split("/", 1)[0] == spec or spec in p.name]


def merge_pools(pools: list[PoolData]) -> PoolData:
    pools = list(pools)
    items = [it for p in pools for it in p.items]
    return PoolData("+".join(p.name for p in pools) or "empty",
                    pools[0].friendly if pools else "条目",
                    pools[0].source if pools else "", items)


def draw_entries(rng, pools: list[PoolData], count: int) -> list[tuple[Any, PoolData]]:
    if not pools:
        return []
    pairs = [(it, p) for p in pools for it in p.items]
    if not pairs:
        return []
    k = min(max(1, int(count)), len(pairs))
    return [pairs[i] for i in rng.sample(range(len(pairs)), k)]


def draw_tags(rng, pools: list[PoolData], count: int) -> list[str]:
    return [it.tags for it, _ in draw_entries(rng, pools, count)]


def expand_template(tpl: str, all_pools: list[PoolData], rng) -> str:
    """__池__ 抽 1 条 / __池#3__ 抽 3 条 / __池~__ 50% 出现 / 支持 glob。"""
    def repl(m):
        name, n, maybe = m.group(1), int(m.group(2) or 1), bool(m.group(3))
        if maybe and rng.random() < 0.5:
            return ""
        tags = draw_tags(rng, resolve_pools(name, all_pools), n)
        return ", ".join(tags) if tags else m.group(0)
    out = TOKEN_RE.sub(repl, tpl or "")
    out = re.sub(r"(,\s*){2,}", ", ", out)
    return out.strip(" ,")


def dedupe_parts(parts: list[str]) -> list[str]:
    """按 tag 去重（保序、大小写不敏感），整段里含逗号的先拆。

    同一个 tag 从两个槽位抽到会写两遍（实测「1girl, 25-ji miku, 25-ji miku」）：
    多出来的那遍不改画面，只让 prompt 变脏、还占 token。人数与质量词尤其容易撞。
    """
    seen: set[str] = set()
    out: list[str] = []
    for chunk in parts:
        keeps: list[str] = []
        for tag in (t.strip() for t in str(chunk or "").split(",")):
            if not tag:
                continue
            key = tag.lower()
            if key in seen:
                continue
            seen.add(key)
            keeps.append(tag)
        if keeps:
            out.append(", ".join(keeps))
    return out


def strip_detail_weights(detail: list[dict]) -> list[dict]:
    """把明细里的 tags 剥掉超重权重（原地改，返回同一个 list）。

    两条抽卡路径（配方 `run_recipe` 与手工卡片 `build_prompt`）都要用：
    prompt 剥了、明细没剥的话，装配区会显示 `(x:1.2)` 而实际出图是 `x`，
    对照就永远对不上；概念索引的 key 也会带一截 `:1.2` 变成孤儿。
    `raw_tags` 留原文，是为了让人看出「这条少了 :1.2 是清理，不是抽错了」。
    """
    for item in detail:
        tags = item.get("tags") if isinstance(item, dict) else None
        if not tags:
            continue
        new_tags = [t for t in (strip_weights(x) for x in tags) if t]
        if new_tags != tags:
            item["raw_tags"] = tags
            item["stripped_weight"] = True
            item["tags"] = new_tags
    return detail


def run_recipe(recipe: dict[str, Any], all_pools: list[PoolData], rng) -> dict:
    """执行一次配方 → {prompt, detail}。detail 记录每个槽位抽到了什么。"""
    parts: list[str] = []
    bg_tail_parts: list[str] = []
    bg_tail = bool(recipe.get("bg_tail"))
    detail: list[dict] = []
    head = str(recipe.get("fixed_head") or "").strip()
    if head:
        parts.append(head)
        detail.append({"slot": "fixed_head", "tags": [head]})
    # 人数由装配面板算好（0 人 no humans / 1 人 1girl / 2 人 1girl, 1boy…），
    # 放在质量词之后、内容之前，和 Danbooru 的书写惯例一致。
    count_tags = str(recipe.get("count_tags") or "").strip()
    if count_tags:
        parts.append(count_tags)
        detail.append({"slot": "count_tags", "tags": [count_tags]})
    for slot in recipe.get("slots") or []:
        name = slot.get("pool")
        if rng.random() > float(slot.get("weight", 1.0)):
            detail.append({"slot": name, "skipped": True, "tags": []})
            continue
        pools = resolve_pools(name or "", all_pools)
        filtered = apply_filter_spec(pools, slot.get("filter", ""))
        free = str(slot.get("free") or "").strip()
        pick = str(slot.get("pick") or "").strip()
        # 意群归属与三态：从 definition 一路透传到 detail，再存进关系表。
        # 以前只靠 pool 字符串前缀（任意值·P1）表达，刷新页面就丢。
        group_key = str(slot.get("group") or "").strip()
        slot_mode = str(slot.get("mode") or "").strip()
        locked: list[str] = []
        from_tags = False       # 锁定的条目不是从池里查到的，而是用它自带的 tags
        entry_pool = ""
        entry_label = ""
        entry_kind = ""
        if free:
            # 手填的任意值：不查池子，也不吃 filter。池里没有的东西一样要能用——
            # 自造词、外部画师名、`(masterpiece:1.2)` 这类 A1111 语法都走这条。
            # 权重修饰符不在这里剥，统一由出口的 strip_weights 处理（规则只写一处）。
            tags = [t.strip() for t in free.split(",") if t.strip()]
            locked = [free]
        elif pick:
            # 锁定优先且不吃 filter：用户明确点了这件衣服，就不该被筛选条件再筛掉。
            hit_entry = pick_entry(pools, pick)
            if hit_entry is None:
                # 换随机范围（选了别的池）不该连坐已锁定的条目：锁的是「这条不变」，
                # 不是「这条必须还在我刚挑的池里」。回退到全部池再找一遍。
                hit_entry = pick_entry(all_pools, pick)
            tags = None
            if hit_entry is not None:
                entry_pool = str(hit_entry[1].name or "")
                entry_kind = str(hit_entry[1].friendly or "")
                entry_label = str(hit_entry[0].label or "")
                tags = [t.strip() for t in str(hit_entry[0].tags or "").split(",") if t.strip()]
            else:
                tags = pick_tags(all_pools, pick)
            if tags is None:
                # 池被禁用 / 条目被删：锁定值自带 tags 时直接用。
                # 「锁定」的承诺是「这一抽不变」，不该因为池被关掉就失效。
                raw = str(slot.get("pick_tags") or "").strip()
                tags = [t.strip() for t in raw.split(",") if t.strip()] or None
                if tags:
                    from_tags = True
                    entry_label = pick
            if tags is None:
                detail.append({
                    "slot": name, "tags": [], "empty": True,
                    "reason": f"锁定的条目「{pick}」在池「{name}」里找不到",
                })
                continue
            locked = [pick]
        else:
            picked_entries = draw_entries(rng, filtered, int(slot.get("count", 1) or 1))
            tags = [it.tags for it, _ in picked_entries]
            if picked_entries:
                entry_pool = str(picked_entries[0][1].name or "")
                entry_kind = str(picked_entries[0][1].friendly or "")
                labels = [str(it.label or "").strip() for it, _ in picked_entries if str(it.label or "").strip()]
                entry_label = " / ".join(labels)
        tags, removed_count = strip_count_tags(tags)
        if tags:
            is_bg = ((str(name or "") == "背景")
                     or (entry_kind == "背景")
                     or any(p.friendly == "背景" for p in pools))
            if bg_tail and is_bg:
                bg_tail_parts.extend(tags)
            else:
                parts.extend(tags)
            item = {"slot": name, "tags": tags}
            if entry_pool:
                item["pool"] = entry_pool
            if entry_label:
                item["label"] = entry_label
            if entry_kind:
                item["kind"] = entry_kind
            if bg_tail and is_bg:
                item["tail_placed"] = True
            if group_key:
                item["group"] = group_key
                item["mode"] = slot_mode
            if locked:
                item["locked"] = locked[0]
            if free:
                item["free"] = True      # 前端据此标「手填」，不和池里抽到的混在一起
            if from_tags:
                item["locked_from_tags"] = True   # 池里查不到，用的是锁定时存下的 tags
            if removed_count:
                item["dropped_count_tags"] = removed_count
            detail.append(item)
        else:
            # 空槽位必须留痕，否则「按池过滤」把池筛掉时用户只看到槽位莫名消失。
            detail.append({
                "slot": name, "tags": [], "empty": True,
                "reason": ("只抽到人数类 tag，已剥离（人数由装配面板统一控制）"
                           if removed_count else
                           "未找到匹配卡池（很可能被抽卡设置里的全局过滤移除）"
                           if not filtered else
                           "池内无匹配条目（检查表单「按池过滤」的关键字）"),
            })
    tpl = recipe.get("template") or ""
    if tpl:
        text = expand_template(tpl, all_pools, rng)
        if text:
            parts.append(text)
            detail.append({"slot": "template", "tags": [text]})
    if bg_tail_parts:
        parts.extend(bg_tail_parts)
    tail = str(recipe.get("fixed_tail") or "").strip()
    if tail:
        parts.append(tail)
        detail.append({"slot": "fixed_tail", "tags": [tail]})
    # 条目原文里手写的 `(long petticoat:1.2)` / `a:1.3` 是 SD1.5 时代的残留：一条条目只该是
    # 「一个概念」，强调程度由人在配方里决定，而不是每条自带 1.2/1.5 把 prompt 拉偏。
    # 只在「写进 prompt 的那一刻」剥掉超重权重，**池子里的原文一个字都不改** ——
    # 卡池页 / 选择器 / 重新导入看到的仍是导入时的样子，清理结果不会被写回数据。
    cleaned: list[str] = []
    for part in parts:
        if not part:
            continue
        fixed = strip_weights(part)
        if fixed:
            cleaned.append(fixed)
    parts = cleaned
    strip_detail_weights(detail)
    prompt = ", ".join(dedupe_parts(parts))
    prompt = re.sub(r"(,\s*){2,}", ", ", prompt).strip(" ,")
    return {"prompt": prompt, "detail": detail}


def sanitize_name(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|\s]+', "_", (name or "").strip() or "未命名配方")
