// 按需悬浮封面 / 画师样图浮层。
// 两件事的共同原则：图按需请求、按 key 缓存、列表里一张都不铺——
// 抽象概念先给文字，鼠标悬停才浮出一张代表图。

import { api } from '../api.js';
import { esc } from '../detail.js';
import { state } from '../store.js';
import { $, view } from '../core/ui.js';
import { coverPopoverHtml } from '../widgets.js';

// ---------------- 按需悬浮封面：挂 body + fixed 定位，绝不被卡片 overflow 裁切 ----------------
const COVER_POP_W = 220;
const COVER_POP_H = 232;
let coverPopHost = null;
let coverOwner = null;

function coverHostEl() {
  if (coverPopHost && coverPopHost.isConnected) return coverPopHost;
  coverPopHost = document.createElement('div');
  coverPopHost.className = 'cover-pop-host';
  coverPopHost.hidden = true;
  document.body.appendChild(coverPopHost);
  return coverPopHost;
}

export function hideCover(el) {
  if (el && el.querySelector) {
    const legacy = el.querySelector('.cover-pop');
    if (legacy) legacy.remove();
  }
  if (!el || coverOwner === el) {
    coverOwner = null;
    if (coverPopHost) coverPopHost.hidden = true;
  }
}

export function paintCover(el, cover) {
  // coverActive 由进入时置位、离开时清除；异步请求返回时若已离开就不显示孤儿浮层
  if (!el || !el.isConnected || el.dataset.coverActive !== '1') return;
  const host = coverHostEl();
  coverOwner = el;
  host.innerHTML = coverPopoverHtml(cover);
  host.hidden = false;
  const r = el.getBoundingClientRect();
  let top = r.bottom + 6;
  if (top + COVER_POP_H > window.innerHeight - 8) {
    top = Math.max(8, r.top - COVER_POP_H - 6);
  }
  const left = Math.max(8, Math.min(r.left, window.innerWidth - COVER_POP_W - 8));
  host.style.left = `${Math.round(left)}px`;
  host.style.top = `${Math.round(top)}px`;
}

export async function showCover(el) {
  if (!el || (coverOwner === el && coverPopHost && !coverPopHost.hidden)) return;
  const key = String(el.dataset.coverKey || '');
  if (!key) return;
  el.dataset.coverActive = '1';
  // 语义卡的外部风格锚点已随卡片给出，无需再打后端
  const direct = el.dataset.coverUrl;
  if (direct) {
    paintCover(el, {
      key, found: true, image_count: Number(el.dataset.coverCount || 0),
      image: { url: direct.startsWith('/api/') ? direct : '' },
    });
    return;
  }
  const cache = state.covers.cache;
  if (cache[key]) { paintCover(el, cache[key]); return; }
  if (state.covers.pending[key]) return;
  state.covers.pending[key] = true;
  try {
    const d = await api.get('/api/concepts/cover?' + new URLSearchParams({ key }));
    cache[key] = d;
    paintCover(el, d);
  } catch (_) {
    paintCover(el, { key, found: false });
  } finally {
    delete state.covers.pending[key];
  }
}

export function onCoverOver(e) {
  const el = e.target.closest ? e.target.closest('[data-cover-key]') : null;
  if (!el || (e.relatedTarget && el.contains(e.relatedTarget))) return;
  showCover(el);
}

export function onCoverOut(e) {
  const el = e.target.closest ? e.target.closest('[data-cover-key]') : null;
  if (!el || (e.relatedTarget && el.contains(e.relatedTarget))) return;
  delete el.dataset.coverActive;
  hideCover(el);
}

// ---------------- 画师样图浮层：名字判断不了画风，得看图 ----------------
// 条目列表在 `overflow:auto` 的小盒子里，浮层挂在行内会被裁掉，挂在 .draw-side
// （同样 overflow:auto）也会被裁。所以浮层单独挂在 body 上，用 position:fixed
// 按行的位置定位——滚列表时直接收起来，不做跟随（跟随要每帧算位置，不值）。
const THUMB_POP_W = 198;
const THUMB_POP_H = 224;
let thumbPop = null;

export function thumbPopEl() {
  if (thumbPop && thumbPop.isConnected) return thumbPop;
  thumbPop = document.createElement('div');
  thumbPop.className = 'thumb-pop';
  thumbPop.hidden = true;
  document.body.appendChild(thumbPop);
  return thumbPop;
}

export function showThumbPop(el) {
  const url = String(el.dataset.thumbUrl || '');
  if (!url) return;
  const pop = thumbPopEl();
  if (pop.dataset.url !== url) {
    pop.dataset.url = url;
    pop.innerHTML = `<img src="${esc(url)}" alt="${esc(el.dataset.thumbName || '画师')} 的风格样图">`;
  }
  pop.hidden = false;
  const r = el.getBoundingClientRect();
  // 优先放右栏外侧；右边没地方就翻到左边，再夹进视口，别跑出屏幕。
  let left = r.right + 10;
  if (left + THUMB_POP_W > window.innerWidth - 8) left = r.left - THUMB_POP_W - 10;
  left = Math.max(8, Math.min(left, window.innerWidth - THUMB_POP_W - 8));
  const top = Math.max(8, Math.min(r.top - 12, window.innerHeight - THUMB_POP_H - 8));
  pop.style.left = `${Math.round(left)}px`;
  pop.style.top = `${Math.round(top)}px`;
}

export function hideThumbPop() {
  if (coverPopHost) {
    coverPopHost.hidden = true;
    coverOwner = null;
  }
  if (!thumbPop) return;
  thumbPop.hidden = true;
  thumbPop.dataset.url = '';
}

export function onThumbOver(e) {
  const el = e.target.closest ? e.target.closest('[data-thumb-url]') : null;
  if (el) showThumbPop(el);
}

export function onThumbOut(e) {
  const el = e.target.closest ? e.target.closest('[data-thumb-url]') : null;
  if (!el || (e.relatedTarget && el.contains(e.relatedTarget))) return;
  hideThumbPop();
}
