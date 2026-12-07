import { api } from '../api.js';
import { state } from '../store.js';
import { conceptDetailHtml } from '../widgets.js';
import { view } from '../core/ui.js';

// 概念详情页（#/concept/<key>）：按概念聚合查看最多 50 张历史出图，支持评分、收藏与加载更多。

export async function renderConceptPage(key) {
  const d = await api.get('/api/concepts/images?'
    + new URLSearchParams({ key, limit: '50', offset: '0' }).toString());
  state.conceptPage = {
    key, label: d.label || key, kind: d.kind || '', pool: d.pool || '',
    items: d.items || [], total: Number(d.total || 0), offset: 0,
  };
  view.innerHTML = conceptDetailHtml(state.conceptPage);
}

export async function conceptMore() {
  const p = state.conceptPage;
  const d = await api.get('/api/concepts/images?' + new URLSearchParams({
    key: p.key, limit: '50', offset: String(p.items.length),
  }).toString());
  p.items = p.items.concat(d.items || []);
  p.total = Number(d.total || p.total);
  view.innerHTML = conceptDetailHtml(p);
}

export const actions = {
  'concept-open': async (btn) => {
    location.hash = '#/concept/' + encodeURIComponent(btn.dataset.key || '');
  },
  'concept-back': async () => {
    location.hash = '#draw';
  },
  'concept-more': async () => {
    await conceptMore();
  },
};
