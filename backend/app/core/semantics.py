# -*- coding: utf-8 -*-
"""画师语义索引：加载离线预算的向量，运行期只做 numpy 余弦检索。

索引由 scripts/build_semantics.py 生成，纯静态文件、可重建、不进数据库。
返回的每个候选都带风格样图地址与命中标签，让眼睛而不是文字做最终判断。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from urllib.parse import quote

import numpy as np

from ..config import ROOT
from . import embed

INDEX_DIR = ROOT / "data" / "semantics"
FALLBACK_THUMBS_DIR = ROOT / "艺术家智能选择" / "artist_style_test_20260526" / "thumbnails"


class SemanticsUnavailable(RuntimeError):
    """索引或编码器未就绪；API 层降级为明确提示，不影响抽卡主流程。"""


@dataclass
class Index:
    meta: dict
    items: list[dict]
    vectors: np.ndarray
    tags: list[str]
    tag_vectors: np.ndarray


_cached: Index | None = None
_cached_sig: tuple | None = None


def _signature() -> tuple:
    names = ("meta.json", "vectors.npy", "tags.json", "tag_vectors.npy")
    out = []
    for n in names:
        p = INDEX_DIR / n
        out.append((p.stat().st_mtime_ns, p.stat().st_size) if p.is_file() else None)
    return tuple(out)


def load() -> Index:
    global _cached, _cached_sig
    sig = _signature()
    if any(x is None for x in sig):
        raise SemanticsUnavailable(
            "语义索引未构建，请运行 python scripts/build_semantics.py")
    if _cached is not None and sig == _cached_sig:
        return _cached
    meta = json.loads((INDEX_DIR / "meta.json").read_text(encoding="utf-8"))
    if meta.get("dim") != embed.DIM:
        raise SemanticsUnavailable("索引维度与当前编码器不一致，请重建索引")
    idx = Index(
        meta=meta,
        items=meta.get("items", []),
        vectors=np.load(INDEX_DIR / "vectors.npy"),
        tags=json.loads((INDEX_DIR / "tags.json").read_text(encoding="utf-8")),
        tag_vectors=np.load(INDEX_DIR / "tag_vectors.npy"),
    )
    if len(idx.vectors) != len(idx.items) or len(idx.tag_vectors) != len(idx.tags):
        raise SemanticsUnavailable("索引文件与元数据条数不一致，请重建索引")
    _cached, _cached_sig = idx, sig
    return idx


def _resolve_thumbs_dir(meta: dict) -> Path | None:
    """优先使用索引记录的相对/绝对目录；目录搬迁失效时自动回退项目内样图目录。"""
    raw = str(meta.get("thumbs_dir") or "").strip()
    if raw:
        cand = Path(raw)
        if not cand.is_absolute():
            cand = ROOT / cand
        if cand.is_dir():
            return cand.resolve()
    if FALLBACK_THUMBS_DIR.is_dir():
        return FALLBACK_THUMBS_DIR.resolve()
    return None


def status() -> dict:
    try:
        idx = load()
        thumbs = _resolve_thumbs_dir(idx.meta)
        return {
            "ready": True,
            "encoder": idx.meta.get("encoder"),
            "dim": idx.meta.get("dim"),
            "count": len(idx.items),
            "tag_count": len(idx.tags),
            "built_at": idx.meta.get("built_at"),
            "source": idx.meta.get("source"),
            "thumbs_ready": thumbs is not None and thumbs.is_dir(),
            "thumbs_count": sum(1 for it in idx.items if it.get("thumb")),
            "embed_ready": embed.is_ready(),
        }
    except SemanticsUnavailable as exc:
        return {"ready": False, "reason": str(exc), "embed_ready": embed.is_ready()}


def thumb_path(index: int) -> Path:
    """按构建时记录的缩略图文件名取图，严格限制在白名单目录内。"""
    idx = load()
    root = _resolve_thumbs_dir(idx.meta)
    if root is None or not root.is_dir():
        raise SemanticsUnavailable("画师样图目录不可用")
    item = next((it for it in idx.items if it.get("index") == index), None)
    name = (item or {}).get("thumb")
    if not name:
        raise SemanticsUnavailable(f"画师 #{index} 没有风格样图")
    p = (root / str(name)).resolve()
    if root not in p.parents or not p.is_file():
        raise SemanticsUnavailable(f"画师 #{index} 的样图不可读")
    return p


def suggest(query: str, top_k: int = 12) -> dict:
    """返回带样图的画师卡片；空查询给精选/核心/收藏作为可浏览的起点。"""
    idx = load()
    q = str(query or "").strip()
    if not idx.items:
        return {"query": q, "items": [], "total": 0, "mode": "empty"}
    if q:
        try:
            qv = embed.encode([q])[0]
        except embed.EmbedUnavailable as exc:
            raise SemanticsUnavailable(str(exc)) from exc
        scores = idx.vectors @ qv
        tag_scores = idx.tag_vectors @ qv
        order = np.argsort(-scores)[:top_k]
        mode = "semantic"
    else:
        scores = np.zeros(len(idx.items), dtype=np.float32)
        tag_scores = np.zeros(len(idx.tags), dtype=np.float32)
        # 核心 > 精选 > 收藏 > 其余，保证空查询也有高质量起点
        rank = np.array([3 if it.get("core") else 2 if it.get("selected")
                         else 1 if it.get("favorite") else 0 for it in idx.items])
        order = np.argsort(-rank, kind="stable")[:top_k]
        mode = "curated"

    items = []
    for i in order:
        src = idx.items[int(i)]
        row = {k: v for k, v in src.items() if k not in ("tag_ids", "text")}
        row["score"] = round(float(scores[int(i)]), 4) if q else None
        row["thumb_url"] = (f"/api/semantics/thumb?index={src['index']}"
                            if src.get("thumb") else None)
        tids = [int(t) for t in src.get("tag_ids", [])
                if 0 <= int(t) < len(idx.tags)]
        if q:
            top = sorted(tids, key=lambda t: -float(tag_scores[t]))[:3]
            row["reason"] = [{"tag": idx.tags[t],
                              "score": round(float(tag_scores[t]), 4)} for t in top]
        else:
            row["reason"] = [{"tag": idx.tags[t]} for t in tids[:3]]
        items.append(row)
    return {"query": q, "items": items, "total": len(items), "mode": mode}


# ---------------- 画师图鉴：条目名 → 风格样图 ----------------
# 画师池（gallery:artists）里只有名字，`dore \(gilles dore\)` 这行字看不出画风。
# 样图文件名是 `<源序号>_<画师名>_result[_时间戳].png`（名字里的空格写成下划线），
# 所以把「条目名」和「文件名」归一到同一个 key 上，名字对得上就有图。
# 只记路径、不复制文件；目录 mtime 变了（换了一批样图）才重扫。

_THUMB_INDEX: dict = {"sig": None, "data": {}}


_ARTIST_PREFIX = re.compile(r"^(artist|rib|character|series|costume)\s*:\s*")


def _norm_artist(name: str, *, keep_prefix: bool = False) -> str:
    s = str(name or "").strip().lower()
    s = s.replace("\\", "").replace("_", " ")
    if keep_prefix:
        # 样图文件名直接用的是池里的原始 tag：`artist:satou daiji` 写成
        # `235_artistsatou_daiji_result.png`（冒号被吃掉，前缀和名字粘在一起）。
        s = s.replace(":", "")
    else:
        # 反过来，池里的标签带 `artist:` / `rib:` 前缀，而有的文件名没有
        s = _ARTIST_PREFIX.sub("", s)
    # `sunna (nilsunna)` 与 `sunna_(nilsunna)_result` 归一时，括号两侧的空格不算差异
    s = re.sub(r"\s*([()\[\]])\s*", r"\1", s)
    return re.sub(r"\s+", " ", s).strip()


def _loose_artist(name: str) -> str:
    """再去掉一切标点：`y(uhki)` / `y-uhki` / `y uhki` 视为同一个画师。
    只做兜底命中；精确 key 优先，避免把两位不同画师认成同一个人。"""
    s = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", _norm_artist(name))
    return s or re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", _norm_artist(name, keep_prefix=True))


def _thumb_root() -> Path:
    try:
        root = _resolve_thumbs_dir(load().meta)
    except SemanticsUnavailable:
        root = FALLBACK_THUMBS_DIR.resolve() if FALLBACK_THUMBS_DIR.is_dir() else None
    if root is None or not root.is_dir():
        raise SemanticsUnavailable("画师样图目录不可用")
    return root


def _artist_index() -> dict:
    root = _thumb_root()
    sig = (str(root), root.stat().st_mtime_ns, root.stat().st_size)
    if _THUMB_INDEX["sig"] == sig:
        return _THUMB_INDEX["data"]
    exact: dict[str, Path] = {}
    loose: dict[str, Path] = {}
    for p in sorted(root.glob("*.png")):
        m = re.match(r"^\d+_(.+?)_result(?:_\d+)?$", p.stem)
        if not m:
            continue
        raw = m.group(1)
        # 同一个文件名登记两种 key：带前缀（`artistsatou_daiji`）与去前缀
        # （`satou daiji`），这样池里两种写法都能命中同一张样图。
        for key in {_norm_artist(raw, keep_prefix=True), _norm_artist(raw)}:
            if not key:
                continue
            # 同一位画师可能有两张样图（`1021_pixel_art` / `1024_pixel_art`）：
            # setdefault 保留第一张，两张都是他的画风，用哪张都对。
            exact.setdefault(key, p)
            loose.setdefault(_loose_artist(key), p)
    data = {"exact": exact, "loose": loose, "root": root}
    _THUMB_INDEX.update(sig=sig, data=data)
    return data


def artist_thumb(name: str) -> Path | None:
    """条目名 → 风格样图；名字对不上（或样图目录没了）返回 None，不抛错。"""
    key = str(name or "").strip()
    if not key:
        return None
    try:
        idx = _artist_index()
    except (SemanticsUnavailable, OSError):
        return None
    for key in (_norm_artist(key, keep_prefix=True), _norm_artist(key),
                _loose_artist(key)):
        hit = idx["exact"].get(key) or idx["loose"].get(key)
        if hit is not None:
            return hit
    return None


_PROFILE_INDEX: dict = {"sig": None, "exact": {}, "loose": {}}


def _profile_lookup() -> tuple[dict, dict]:
    sig = _signature()
    if _PROFILE_INDEX["sig"] == sig:
        return _PROFILE_INDEX["exact"], _PROFILE_INDEX["loose"]
    idx = load()
    exact: dict[str, dict] = {}
    loose: dict[str, dict] = {}
    for it in idx.items:
        raw = str(it.get("name") or "").strip()
        if not raw:
            continue
        for k in {_norm_artist(raw, keep_prefix=True), _norm_artist(raw)}:
            if k:
                exact.setdefault(k, it)
                loose.setdefault(_loose_artist(k), it)
    _PROFILE_INDEX.update(sig=sig, exact=exact, loose=loose)
    return exact, loose


def artist_profile(name: str) -> dict | None:
    """按画师名返回深度研判档案 + 样图地址（供抽卡结果卡翻面与画风模式直接渲染）。"""
    raw = str(name or "").strip()
    if not raw:
        return None
    hit = None
    try:
        exact, loose = _profile_lookup()
        for k in (_norm_artist(raw, keep_prefix=True), _norm_artist(raw), _loose_artist(raw)):
            hit = exact.get(k) or loose.get(k)
            if hit is not None:
                break
    except SemanticsUnavailable:
        hit = None
    has_img = artist_thumb(raw) is not None
    if hit is None and not has_img:
        return None
    thumb_ok = False
    try:
        thumb_ok = _thumb_root().is_dir()
    except SemanticsUnavailable:
        thumb_ok = False
    thumb_url = None
    if thumb_ok and hit and hit.get("thumb"):
        thumb_url = f"/api/semantics/thumb?index={hit['index']}"
    elif thumb_ok and has_img:
        thumb_url = "/api/semantics/artist-thumb?name=" + quote(raw, safe="")
    if hit is None:
        return {"name": raw, "thumb_url": thumb_url, "core": False,
                "selected": False, "favorite": False}
    return {
        "index": hit.get("index"),
        "name": hit.get("name") or raw,
        "alias_cn": hit.get("alias_cn") or "",
        "genre": hit.get("genre") or "",
        "weight": hit.get("weight") or "",
        "tips": hit.get("tips") or "",
        "description": hit.get("description") or "",
        "styles_cn": (hit.get("styles_cn") or [])[:6],
        "core": bool(hit.get("core")),
        "selected": bool(hit.get("selected")),
        "favorite": bool(hit.get("favorite")),
        "thumb_url": thumb_url,
    }
