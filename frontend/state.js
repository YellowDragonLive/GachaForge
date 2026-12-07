// 应用状态与持久化的唯一出口。
//
// 依赖：只 import widgets.js 的 makePerson/makeScene（纯函数），不碰 DOM/API。

import { makePerson, makeScene } from './widgets.js';

export const LAST_SESSION_KEY = 'gacha_last_session';
export const FORM_KEY = 'gacha_draw_form';
export const ASM_KEY = 'gacha_assembly_v2';
export const FACET_KEY = 'gacha_facets_v1';

/** 创建初始 state。视图只有一个字段 view。 */
export function createState() {
  return {
    recipes: [], profiles: [], pools: [], batches: [], jobs: [], images: [],
    config: {}, comfy: {}, models: {}, session: null, draws: [], warnings: [],
    view: 'draw', editingRecipe: null, openPool: null,
    drawJobs: {}, drawImages: {}, drawPrompts: {},
    tuning: false, tuneDraft: null, settingsPid: null,
    selectedDrawIdx: 0, flippedCards: {}, cardImgIdx: {},
    gallery: { favorite: '', origin: '', min_rating: 0 },
    assembly: {
      enabled: true, people: [makePerson(1)], scene: makeScene(), nextUid: 2,
      picking: null, entries: [], entriesTotal: 0, entriesLoading: false,
      pickerPool: '', pickerQ: '', pickerPoolQ: '', pickerLocked: false,
      facetGroups: [], facetLoading: false, facetCache: {},
      stageFocusUid: 1, stageCam: null,
    },
    facets: {},
    vocab: { ready: null, items: [], q: '', scope: '', uid: 0, open: false, loading: false },
    form: {
      pulls: 3, count: 1, seed: '', gen_profile_id: '',
      drawLens: 'inspire', bgTail: true, roiZoom: false, compareRef: false,
      stage3dWide: false,
    },
    semantics: { ready: null, reason: '', items: [], q: '', mode: '' },
    covers: { cache: {}, pending: {} },
    conceptPage: { key: '', label: '', kind: '', pool: '', items: [], total: 0, offset: 0 },
  };
}

/** 表单持久化的唯一出口。 */
export function persistForm(state) {
  sessionStorage.setItem(FORM_KEY, JSON.stringify({ ...state.form }));
}

/** 恢复表单：用默认对象做底，逐字段合并——绝不整体替换，否则新字段/未存字段会丢。 */
export function restoreForm(state) {
  const raw = sessionStorage.getItem(FORM_KEY);
  if (!raw) return;
  try {
    const saved = JSON.parse(raw);
    if (saved && typeof saved === 'object') Object.assign(state.form, saved);
  } catch (_) { /* 坏数据忽略，用默认值 */ }
}

/** 通用防抖。 */
export function debounce(fn, ms) {
  let timer = null;
  const wrapped = (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), ms);
  };
  wrapped.cancel = () => clearTimeout(timer);
  return wrapped;
}

/** 切片选择的唯一写出口。空数组直接删键，避免 localStorage 里堆一堆 `[]`。 */
export function persistFacets(state) {
  try {
    const clean = {};
    Object.entries(state.facets || {}).forEach(([pool, slugs]) => {
      const list = (slugs || []).filter(Boolean);
      if (list.length) clean[pool] = list;
    });
    localStorage.setItem(FACET_KEY, JSON.stringify(clean));
  } catch (_) { /* 隐私模式：切片只是丢一次配置，不影响抽卡 */ }
}

export function restoreFacets(state) {
  try {
    const saved = JSON.parse(localStorage.getItem(FACET_KEY) || '{}');
    state.facets = (saved && typeof saved === 'object') ? saved : {};
  } catch (_) { state.facets = {}; }
}
