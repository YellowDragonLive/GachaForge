import { $ } from '../core/ui.js';
import { api, friendlyError } from '../api.js';
import { cut, esc } from '../detail.js';
import { ASM_KEY, persistFacets, persistForm } from '../state.js';
import { state } from '../store.js';
import { DOLL_PARTS, PERSON_SLOTS, SCENE_SLOTS, assemblyIsEmpty, countTagsFor, dollFigureHtml, facetChipsHtml, makePerson, makeScene, matchQuery, personTitle, poolChipsHtml, poolSearchText, portraitKeys, queryWords, rankPools, sceneStageHtml } from '../widgets.js';
import { refresh } from '../core/router.js';
import { setQfCount } from './quickfilter.js';
import { vocabSuggestHtml } from './vocab.js';
import { DEFAULT_CAMERA } from '../stage3d/lexicon_space.js';
import { buildStage3dPanelHtml } from '../stage3d/stage_panel.js';
import { setStage3DCameraPreset } from '../stage3d/stage_runtime.js';

// 装配面板：场景 / 人物。
// 人数是「人物卡的张数」，不是开关：删卡就少一个人，0 张就是纯场景图。
// 所有对抽卡台的整页刷新一律走 refresh('draw')——抽卡视图在 views/draw，
// 这里 import 它就是循环依赖。

// ---------------- 装配面板：场景 / 人物 ----------------
// 人数是「人物卡的张数」，不是开关：删卡就少一个人，0 张就是纯场景图。

export function asmSummaryText() {
  const a = state.assembly;
  const n = a.people.length;
  const base = n ? `${n} 人 · ${countTagsFor(a.people)}` : '纯场景 · 无人物';
  // 全关是默认状态，必须写在标题上：否则「什么都没开」看起来像面板坏了
  if (assemblyIsEmpty(a)) return `${base} · 全关`;
  // 意群自由输入会真的进 prompt；不露头的话出图对不上
  const groups = [a.scene, ...a.people].filter((g) => g && String(g.extra || '').trim()).length;
  return groups ? `${base} · ${groups} 个意群带自定义词` : base;
}

export function assemblyPanelHtml() {
  if (state.form && state.form.stage3dMode !== false) {
    return buildStage3dPanelHtml({ asmPickerHtml, asmGroupInputHtml });
  }
  const a = state.assembly;
  const tab = a.tab === 'scene' ? 'scene' : 'people';
  return `<div class="asm">
    <div class="asm-tabs">
      <button type="button" class="asm-tab${tab === 'scene' ? ' on' : ''}"
        data-act="asm-tab" data-v="scene">场景</button>
      <button type="button" class="asm-tab${tab === 'people' ? ' on' : ''}"
        data-act="asm-tab" data-v="people">人物 · ${a.people.length}</button>
      <button type="button" class="asm-tab"
        data-act="s3d-toggle" title="切回 3D 轨道相机与骨骼整备舞台">🧊 3D 舞台</button>
    </div>
    <div class="asm-body">${tab === 'scene' ? asmSceneHtml() : asmPeopleHtml()}</div>
  </div>`;
}

/**
 * 意群自由输入：每个场景 / 每个人物卡各一个。
 *
 * 输入框是「查询工具」，g.extra 是「已确认的英文 tag 串」——两者分离，
 * 所以中文查询词绝不会误进 prompt。词表本质是 英文↔中文 的 map：
 *   中文输入 → 中文候选 → 点选写入对应英文
 *   英文输入 → 英文候选 → 点选写入英文本身
 * 候选一律显示「主语言 · 对照语言」双语；写进 prompt 的永远是英文 tag。
 * 已选词以 chip 展示，可点 × 删除；输入框回车可原样追加一个英文 tag（逃生口）。
 */
export function asmGroupInputHtml(scope, uid, label) {
  const g = scope === 'scene' ? state.assembly.scene
    : state.assembly.people.find((p) => p.uid === uid);
  if (!g) return '';
  const active = state.vocab.scope === scope
    && Number(state.vocab.uid || 0) === Number(uid || 0);
  // 输入框显示草稿（g.draft），不是全局 q：草稿按意群各存各的，
  // 切到别的人物卡再切回来，已经打的字还在。q 只用于查候选。
  const shown = String(g.draft != null ? g.draft : (active ? state.vocab.q : '') || '');
  const words = String(g.extra || '').split(',').map((x) => x.trim()).filter(Boolean);
  const su = `data-scope="${scope}" data-uid="${uid || 0}"`;
  const chips = words.map((w, i) => `<span class="vocab-chip" title="已选词，点 × 删除">${esc(cut(w, 30))}
    <button type="button" data-act="vocab-del" data-i="${i}" ${su} title="删除这个词">×</button></span>`).join('');
  return `<div class="asm-extra${words.length ? ' on' : ''}" ${su}>
    <span class="asm-extra-k">${esc(label)} · 自由词</span>
    <input type="text" class="asm-extra-q" data-act="asm-extra" ${su}
      value="${esc(shown)}" placeholder="输入 黑发 / silver hair 查词表，点候选加入"
      autocomplete="off" spellcheck="false"
      title="中英文都能查；候选显示双语，点一下把英文写进这个词群；回车按原样加入">
  </div>
  ${words.length ? `<div class="vocab-chosen" ${su}>${chips}</div>` : ''}
  <div class="vocab-suggest" ${su} ${active && state.vocab.open ? '' : 'hidden'}>${active ? vocabSuggestHtml() : ''}</div>`;
}

export function asmSceneHtml() {
  const a = state.assembly;
  const scene = a.scene;
  const open = (k) => a.picking && a.picking.scope === 'scene' && a.picking.key === k;
  const part = (key, label, side) => asmPartHtml(scene[key], {
    label, key, scope: 'scene', open: open(key), side,
  });
  // 场景也是一张图：虚线画框里点画面 = 背景、点色点 = 画风、点左下角签名 = 画师、
  // 点画框 = 构图。
  return `<div class="stage-grid">
    ${part('background', '背景', 'l')}
    ${part('style', '画风', 'r')}
    <div class="doll doll-stage">${sceneStageHtml(scene)}</div>
    ${part('artist', '画师', 'l')}
    ${part('composition', '构图', 'r')}
  </div>
  ${asmGroupInputHtml('scene', 0, '场景意群')}
  ${a.picking && a.picking.scope === 'scene' ? asmPickerHtml(a.picking.key) : ''}
  <p class="hint" style="margin:8px 0 0">画风 / 画师对所有人物统一生效。场景全关 = 白底纯人物。</p>`;
}

export function asmPeopleHtml() {
  const a = state.assembly;
  const cards = a.people.map((p, i) => asmPersonCard(p, i)).join('');
  if (!a.people.length) {
    // 0 张卡 = 纯场景图。空位也摆一个虚线小人：一眼看出「这里本该站个人」。
    return `<div class="asm-empty">
      <div class="doll doll-person is-empty">${dollFigureHtml({}, { ghost: true })}</div>
      <p class="hint">0 个人物 = 纯场景图，prompt 会写 no humans。点下面加人。</p>
    </div>
    <button type="button" class="asm-add" data-act="asm-add">＋ 添加人物</button>`;
  }
  return `${cards}
    <button type="button" class="asm-add" data-act="asm-add">＋ 添加人物</button>`;
}

/**
 * 一张人物卡 = 身体部位面板：角色条在头顶，左右两列是「部位 → 当前值」，
 * 中间是虚线小人。点左/右的格子或直接点身体，都打开同一格的条目选择器。
 */
export function asmPersonCard(p, idx) {
  const a = state.assembly;
  const picking = a.picking && a.picking.scope === 'person' && a.picking.uid === p.uid
    ? a.picking.key : null;
  const g = p.gender || 'female';
  const gBtn = (v, t) => `<button type="button" class="${g === v ? 'on' : ''}"
    data-act="asm-gender" data-uid="${p.uid}" data-v="${v}">${t}</button>`;
  const role = p.slots.role || {};
  const name = personTitle(p);
  const keys = portraitKeys(role);
  const part = (key, side) => asmPartHtml(p.slots[key], {
    label: (DOLL_PARTS.find((d) => d.key === key) || {}).label || key,
    key, uid: p.uid, open: picking === key, side,
  });
  return `<div class="char-sheet${picking ? ' picking' : ''}" data-uid="${p.uid}">
    <div class="char-head">
      <span class="char-idx">P${idx + 1}</span>
      <span class="char-name" title="${esc(name || '角色交给骰子')}">${esc(name || '随机角色')}</span>
      ${keys.length ? `<button type="button" class="asm-hist-link" data-act="asm-portrait" data-uid="${p.uid}"
        data-portrait="${esc(keys.join(','))}" data-title="${esc(name)}" title="查看该角色历史出图">图鉴</button>` : ''}
      <span class="asm-gender">${gBtn('female', '女')}${gBtn('male', '男')}${gBtn('other', '其他')}</span>
      <span class="asm-card-ops">
        <button type="button" data-act="asm-copy" data-uid="${p.uid}">复制</button>
        <button type="button" data-act="asm-del" data-uid="${p.uid}">移除</button>
      </span>
    </div>
    <div class="char-body">
      ${asmPartHtml(role, { label: '角色', key: 'role', uid: p.uid, open: picking === 'role', side: 'role' })}
      ${part('hair', 'l')}
      ${part('face', 'r')}
      <div class="doll doll-person">
        <button type="button" class="doll-art" data-act="asm-portrait" data-uid="${p.uid}"
          data-portrait="${esc(keys.join(','))}" data-title="${esc(name)}"
          title="${keys.length ? '点这里看这个角色出过的全部历史图'
            : '点这里锁角色；出过图之后这块就是他的立绘'}"></button>
        ${dollFigureHtml(p.slots, { uid: p.uid, gender: g })}
      </div>
      ${part('outfit', 'l')}
      ${part('gear', 'r')}
      ${part('action', 'wide')}
    </div>
    ${asmGroupInputHtml('person', p.uid, `P${idx + 1} 意群`)}
    ${picking ? asmPickerHtml(picking) : ''}
  </div>`;
}

/** 一格槽位（左/右列成员、角色条、场景格共用）：点开就是这一格的条目选择器。 */
export function asmPartHtml(cfg, { label, key, uid, scope = 'person', open, side = '' }) {
  const c = cfg || { mode: 'off', pick: '', kind: '' };
  const mode = c.mode || 'off';
  // 锁定的值有两种来源：从池里点的条目（pick）和用户手写的任意值（free）。
  // 手填值挂 is-free，格子上用不同边框区分——一眼看出「这个不是池里的东西」。
  const hand = mode === 'locked' && !c.pick && !!c.free;
  const val = mode === 'locked' ? (c.pick || c.free || '已锁定')
    : (mode === 'off' ? '关闭' : '随机');
  // 「随机」不是从所有池乱摇：用户挑过池就是「在这个池里摇」，没挑过就是该部位
  // 整类池。两种范围都得写出来——同一格今天摇「人物-动作」、明天摇动作类 61 个池，
  // 用户无从判断。窄格放不下全名：省略 + title 给全名，不悄悄丢信息。
  const pool = mode === 'random' ? (String(c.pool || '') || `${c.kind || '全部'}池`) : '';
  const poolFull = mode === 'random' && !c.pool ? `${c.kind || '全部'}类的全部池` : pool;
  const attrs = scope === 'scene'
    ? `data-scope="scene" data-key="${key}"`
    : `data-scope="person" data-uid="${uid}" data-key="${key}"`;
  return `<button type="button" class="part m-${mode}${open ? ' open' : ''}${hand ? ' is-free' : ''}${side ? ' side-' + side : ''}"
    data-act="asm-open" ${attrs}
    title="${esc(`${label}：${val}${pool ? `（范围：${poolFull}）` : ''}${hand ? '（手填）' : ''}`)}">
    <span class="part-k"><i class="stat-dot"></i>${esc(label)}</span>
    <span class="part-v">${esc(mode === 'locked' ? cut(val, 20) : val)}${
      pool ? `<i class="part-pool">${esc(cut(pool, 12))}</i>` : ''}</span>
  </button>`;
}

/**
 * 一行条目。画师池的条目带风格样图地址（后端按画师名配好的）：
 * 行尾挂一个「图」标，悬停 / 聚焦时浮出那位画师的样图——
 * 名字是 `dore (gilles dore)` 还是 `nawakena`，光看字判断不了画风。
 * 浮层不进 DOM 常驻、不在行内铺 <img>：一千多条画师名一次铺图会拖垮列表。
 */
export function asmEntryRow(e, showPool) {
  const thumb = String(e.thumb_url || '');
  const eye = thumb
    ? `<span class="asm-entry-eye" title="悬停看这位画师的风格样图">图</span>` : '';
  const cover = thumb
    ? ` data-thumb-url="${esc(thumb)}" data-thumb-name="${esc(e.label)}"` : '';
  return `<button type="button" class="asm-entry${thumb ? ' has-thumb' : ''}"${cover}
    data-act="asm-pick" data-label="${esc(e.label)}" data-tags="${esc(e.tags || '')}"
    title="${esc([e.tags || '', e.pool || ''].filter(Boolean).join(' · '))}">
    <span class="asm-entry-label">${esc(cut(e.label, 42))}</span>
    ${eye}
    ${showPool ? `<span class="asm-entry-pool">${esc(cut(e.pool, 16))}</span>` : ''}
  </button>`;
}

export function asmEntriesHtml() {
  const a = state.assembly;
  if (a.entriesLoading) return '<div class="hint">加载中…</div>';
  const list = a.entries || [];
  if (!list.length) return '<div class="hint">没有匹配条目：换个词试试（支持半截词，如 black h），或点池 chip 限定范围</div>';
  // 已经选定单池时，每行右侧再写一遍同一个池名是废话，把宽度让给条目名。
  // 搜索跨池时不算「单池」，仍按池分组，否则看不出这条来自哪儿。
  const single = a.pickerPool && (!a.pickerQ || a.pickerLocked);
  if (single) return list.map((e) => asmEntryRow(e, false)).join('');

  // 「全部」= 多池混排（后端每池只给几条）。按池分组，组顺序跟匹配度走，
  // 组头本身就是「只看这一池」的按钮 —— 想深挖点一下就行，不用回去找 chip。
  const groups = new Map();
  list.forEach((e) => {
    const k = String(e.pool || '');
    if (!groups.has(k)) groups.set(k, []);
    groups.get(k).push(e);
  });
  const order = rankPools(state.pools, asmPickingKind(), a.picking && a.picking.key)
    .map((p) => p.name);
  const names = [...groups.keys()].sort((x, y) => {
    const ix = order.indexOf(x), iy = order.indexOf(y);
    return (ix < 0 ? 1e6 : ix) - (iy < 0 ? 1e6 : iy);
  });
  return names.map((name) => `<div class="asm-group" data-act="asm-pick-pool"
      data-v="${esc(name)}" title="只看「${esc(name)}」">${esc(cut(name, 26))}</div>`
    + groups.get(name).map((e) => asmEntryRow(e, false)).join('')).join('');
}

/** 当前选择器那一格的类别（kind），「全部」模式给组排序用。 */
export function asmPickingKind() {
  const pk = state.assembly.picking;
  if (!pk) return '';
  const def = [...SCENE_SLOTS, ...PERSON_SLOTS].find((d) => d.key === pk.key);
  return def ? def.kind : '';
}

export function asmCountHtml() {
  const a = state.assembly;
  const scope = a.pickerQ && !a.pickerLocked ? ' · 跨全部匹配池搜索' : '';
  return `共 ${a.entriesTotal || 0} 条${a.entriesTotal > 60 ? ' · 只显示前 60 条，用搜索缩小' : ''}${scope}`;
}

// ---------------- 池内切片（facet） ----------------
// 用户口径：「随便改池子是伪需求，真正的需求是细化池子」。所以不做「排除光头」
// 这类减法语法，而是让池自己能切：选中一个池后，把它的维度摆在条目列表上方。
// 一个都不选 = 整池，与没有这个功能时完全一致。

/** 当前池已选的切片 slug。按池各记各的，跨会话保留（localStorage）。 */
export function asmSelectedFacets() {
  const pool = String(state.assembly.pickerPool || '');
  if (!pool) return [];
  return (state.facets || {})[pool] || [];
}

/** 没有可切维度时返回空串，靠 CSS `:empty` 收掉高度，不留一条空行。 */
export function asmFacetsHtml() {
  const a = state.assembly;
  if (a.facetLoading) return '<span class="hint">切片加载中…</span>';
  return facetChipsHtml(a.facetGroups, asmSelectedFacets());
}

/** 拉当前池的切片定义。按池缓存：切回同一池不再请求。 */
export async function asmLoadFacets() {
  const a = state.assembly;
  const pool = String(a.pickerPool || '');
  a.facetGroups = [];
  if (!pool) return;
  const hit = (state.pools || []).find((p) => p.name === pool);
  if (!hit || !hit.id) return;
  if (a.facetCache[pool]) { a.facetGroups = a.facetCache[pool]; return; }
  a.facetLoading = true;
  try {
    const data = await api.get(`/api/pools/${hit.id}/facets`);
    a.facetCache[pool] = data.groups || [];
    if (a.pickerPool === pool) a.facetGroups = a.facetCache[pool];
  } catch (_) {
    a.facetGroups = [];          // 切片是增强：拉不到就当没有，不影响选条目
  } finally {
    a.facetLoading = false;
  }
}

/** 点切片：组内互斥、组间叠加；再点一次取消。只重画切片行与条目列表，不失焦。 */
export async function asmToggleFacet(slug) {
  const a = state.assembly;
  const pool = String(a.pickerPool || '');
  if (!pool) return;
  const key = String(slug || '');
  const cur = asmSelectedFacets();
  let next;
  if (!key) {
    next = [];
  } else if (cur.includes(key)) {
    next = cur.filter((s) => s !== key);
  } else {
    const group = (a.facetGroups || []).find((g) => (g.options || []).some((o) => o.slug === key));
    const same = group ? group.options.map((o) => o.slug) : [];
    next = [...cur.filter((s) => !same.includes(s)), key];
  }
  const map = { ...(state.facets || {}) };
  if (next.length) map[pool] = next; else delete map[pool];
  state.facets = map;
  persistFacets(state);
  const box = $('#asmFacetList');
  if (box) box.innerHTML = asmFacetsHtml();
  await asmLoadEntries();
}

export function asmPickerHtml(key) {
  const a = state.assembly;
  const def = [...SCENE_SLOTS, ...PERSON_SLOTS].find((d) => d.key === key);
  const kind = def ? def.kind : '';
  const label = (def && def.label) || (key === 'role' ? '角色' : key);
  const cfg = asmCurrentCfg();
  const ranked = rankPools(state.pools, kind, key);
  const picked = a.pickerPool;
  // 选了池但在匹配池里找不到 = 冷存池（用户自己关掉的）。它不进 chip 行、也不参与抽卡，
  // 必须在选择器里说清楚，否则「挑了池、锁了条目、抽卡却空」永远是个谜。
  const cold = !!picked && !ranked.some((p) => p.name === picked);
  return `<div class="asm-picker">
    <div class="asm-picker-head"><i class="stat-dot"></i>${esc(label)} · 选条目或改状态
      <span class="asm-picker-kind">${kind ? `${ranked.length} 池匹配` : ''}</span>
    </div>
    <div class="row">
      <button type="button" class="chip${cfg && cfg.mode === 'random' ? ' on' : ''}"
        data-act="asm-mode" data-v="random">随机</button>
      <button type="button" class="chip${cfg && cfg.mode === 'off' ? ' on' : ''}"
        data-act="asm-mode" data-v="off">关闭</button>
      <span class="hint" style="flex:1">点条目即固定，之后每抽都不变${
        kind === '画师' ? '；带「图」的悬停看画风样图' : ''}</span>
      <button type="button" class="btn small" data-act="asm-close">收起</button>
    </div>
    <div class="row asm-pool-q"><input type="text" class="qf" data-asm-pool-q
      value="${esc(a.pickerPoolQ)}" placeholder="筛选卡池：如 服装 / hair"
      style="max-width:999px" autocomplete="off" spellcheck="false"
      title="输入池名片段，chip 行只留命中的池">
      <span class="hint" data-qf-count="asmPoolList"></span></div>
    <div class="asm-pools" id="asmPoolList">${poolChipsHtml(state.pools, kind, key, picked, 8, a.pickerPoolQ)}</div>
    ${cold ? `<p class="hint asm-cold">「${esc(cut(picked, 22))}」是冷存池：能挑条目锁定，
      但不参与随机抽卡（这一格的随机范围按整类算）</p>` : ''}
    <div class="asm-facets" id="asmFacetList">${asmFacetsHtml()}</div>
    <div class="row" style="margin-top:6px">
      <select class="asm-pool" data-act="asm-pool" title="全部 ${ranked.length} 池">${asmPoolOptionsHtml(ranked, picked)}</select>
      <input type="text" class="asm-q" data-act="asm-q" value="${esc(a.pickerQ)}"
        placeholder="搜条目，也可直接写任意 tag（英文，不限池子）"
        title="池里的条目点一下就锁定；池里没有的词，用下面那颗「直接写进 prompt」">
    </div>
    <div class="asm-entries">${asmEntriesHtml()}</div>
    <div class="asm-free-slot">${asmFreeRowHtml()}</div>
    <div class="hint asm-count">${asmCountHtml()}</div>
  </div>`;
}

/**
 * 「池里没有的东西也要能用」：把搜索框里的词直接写成 prompt 的一个 tag。
 * 只打过字才出现 —— 空着时它是纯噪音 + 白占一行高度。
 * 有命中时是「没找到？」，零命中时加重（池里根本不存在，这是唯一出路）。
 */
export function asmFreeRowHtml() {
  const a = state.assembly;
  const q = String(a.pickerQ || '').trim();
  if (!q) return '';
  const n = (a.entries || []).length;
  const k = n ? '没找到？' : '池里没有';
  return `<button type="button" class="asm-free${n ? '' : ' strong'}"
    data-act="asm-free" data-v="${esc(q)}"
    title="不查池子，直接把这段文字当一个 tag 写进 prompt（逗号可分隔多个）">
    <span class="asm-free-k">${k}</span>把「${esc(cut(q, 40))}」直接写进 prompt
  </button>`;
}

/** 下拉兜底：chip 行只摆前 8 个匹配池，剩下的都在这里，选哪池都行。
 * 冷存池不进推荐（chip 行），但必须出现在下拉里 —— 否则「action 这个池明明导入过，
 * 选择器里怎么没有」永远是个谜；名字前挂（冷存）说明它为什么排在最后。 */
export function asmPoolOptionsHtml(ranked, current, q = '') {
  const extra = state.pools.filter((p) => p && p.enabled === false
    && String(p.kind || '') === String(asmPickingKind() || '')
    && !ranked.some((r) => r.name === p.name));
  const list = [...ranked, ...extra];
  const words = queryWords(q);
  // 别名一起搜：打「艺术家」要能选到「画师图鉴」。
  const hit = words.length
    ? list.filter((p) => matchQuery(poolSearchText(p), q))
    : list;
  const total = hit.reduce((s, p) => s + Number(p.item_count || 0), 0);
  const opts = [`<option value="">${words.length ? '筛选后' : '全部'} ${total} 条</option>`];
  hit.forEach((p) => {
    const name = String(p.name || '');
    const mark = p.enabled === false ? '（冷存）' : '';
    opts.push(`<option value="${esc(name)}"${name === current ? ' selected' : ''}>${mark}${esc(cut(name, 34))} · ${p.item_count || 0}</option>`);
  });
  if (words.length && !hit.length) opts.push('<option value="">没有匹配的池</option>');
  return opts.join('');
}

/** 池筛选只重画 chip 行 + 下拉，不碰外层输入框（否则每敲一字就失焦）。 */
export function refreshAsmPools() {
  const a = state.assembly;
  if (!a.picking) return;
  const def = [...SCENE_SLOTS, ...PERSON_SLOTS].find((d) => d.key === a.picking.key);
  const kind = def ? def.kind : '';
  const ranked = rankPools(state.pools, kind, a.picking.key);
  const box = $('#asmPoolList');
  if (box) box.innerHTML = poolChipsHtml(state.pools, kind, a.picking.key, a.pickerPool, 8, a.pickerPoolQ);
  const sel = $('.asm-pool');
  if (sel) sel.innerHTML = asmPoolOptionsHtml(ranked, a.pickerPool, a.pickerPoolQ);
  const words = queryWords(a.pickerPoolQ);
  setQfCount('asmPoolList',
    words.length ? ranked.filter((p) => matchQuery(poolSearchText(p), a.pickerPoolQ)).length : ranked.length,
    a.pickerPoolQ);
}

export function asmCurrentCfg() {
  const pk = state.assembly.picking;
  if (!pk) return null;
  if (pk.scope === 'scene') return state.assembly.scene[pk.key];
  const p = state.assembly.people.find((x) => x.uid === pk.uid);
  return p ? p.slots[pk.key] : null;
}

/**
 * 打开某一格的选择器：先按该格类别拉一批条目（空 q = 前 60 条）。
 * 默认落在「匹配度最高的池」上——点衣着就直接看到能穿的衣服，而不是 106 池
 * 按导入顺序混出来的前 60 条；想跨池就点 chip 行的「全部」。
 */
export async function asmOpenPicker(scope, uid, key) {
  const a = state.assembly;
  a.picking = { scope, uid, key };
  a.entries = []; a.entriesTotal = 0; a.pickerQ = '';
  a.pickerPoolQ = ''; a.pickerLocked = false;
  const def = [...SCENE_SLOTS, ...PERSON_SLOTS].find((d) => d.key === key);
  const ranked = rankPools(state.pools, def ? def.kind : '', key);
  // 默认落在「能按维度细化」的匹配池上：点衣着该先看到能选连衣裙/泳装的 190 条，
  // 而不是 740 条一整套的组合预设（那个池没有切片，进去只能整池盲抽）。
  // chip 行顺序不动，只是落点变聪明——想换池一点就到。
  const best = ranked.find((p) => Number(p.item_count || 0) > 0 && Number(p.facet_groups || 0) > 0)
    || ranked.find((p) => Number(p.item_count || 0) > 0);
  // 上次在这一格挑过的池优先：默认池只是「没挑过」时的落点，不能反过来把用户
  // 亲手选的池冲掉（关掉再打开就回到默认池 = 选了等于没选）。
  const cfg = asmCurrentCfg() || {};
  const remembered = String(cfg.pool || '');
  const alive = remembered && (state.pools || []).some((p) => p && p.name === remembered);
  a.pickerPool = alive ? remembered : (best ? String(best.name) : '');
  // 明确挑过池 = 范围已锁定，搜索也不该跨池；首次打开（默认池）保持跨池搜索。
  a.pickerLocked = !!alive;
  a.facetGroups = [];
  await asmLoadFacets();
  await refresh('draw');
  await asmLoadEntries();
}

/**
 * 把「当前挑的池」写进这一格。以前池选择只活在全局 pickerPool 里，
 * 关掉选择器就没了 —— 格子写着「随机」，实际范围却随上次浏览而变。
 * pool 是给人看的名字，pool_slug 是给后端精确命中用的（中文名会被子串匹配带走）。
 */
export function asmSetSlotPool(name) {
  const cfg = asmCurrentCfg();
  if (!cfg) return;
  const pool = String(name || '');
  const hit = (state.pools || []).find((p) => p && p.name === pool);
  // 冷存池（用户自己关掉的）不参与抽卡：写进随机范围等于挂一个抽不到的标签。
  // 它仍然能浏览、能锁定条目——锁定的值自带 tags，不依赖池是否启用。
  if (hit && hit.enabled === false) {
    cfg.pool = '';
    cfg.pool_slug = '';
  } else {
    cfg.pool = pool;
    cfg.pool_slug = hit ? String(hit.slug || '') : '';
  }
  saveAssembly();
}

/** 点池 chip：只换池，不重建输入框，保留搜索词与焦点。 */
export async function asmPickPool(name) {
  const a = state.assembly;
  if (!a.picking) return;
  a.pickerPool = String(name || '');
  // 手动点过 chip = 明确要看这一池，搜索也不再跨池；点「全部」则解锁恢复跨池
  a.pickerLocked = !!a.pickerPool;
  asmSetSlotPool(a.pickerPool);   // 记住这一格的范围，重开选择器 / 出图都按它
  a.facetGroups = [];             // 换池先清空，否则会闪一下上一池的切片
  await asmLoadFacets();
  await refresh('draw');          // chip 高亮、下拉选中值、格子上的池名都要跟着变
  await asmLoadEntries();
}

export async function asmLoadEntries() {
  const a = state.assembly;
  if (!a.picking) return;
  const token = a.picking;    // 过期防护：等待期间换了格，旧响应不许写进新格的列表
  const def = [...SCENE_SLOTS, ...PERSON_SLOTS].find((d) => d.key === a.picking.key);
  const kind = def ? def.kind : '';
  a.entriesLoading = true;
  const box = $('.asm-entries');
  if (box) box.innerHTML = '<div class="hint">加载中…</div>';
  try {
    const qs = new URLSearchParams({ kind, limit: 60 });
    if (a.pickerQ) qs.set('q', a.pickerQ);
    // 搜索 = 跨池。默认落在「匹配度最高的池」只是浏览起点；一旦打了字，就该在这一类
    // 的所有池里找 —— `black h` 想命中 `black hair`，而 hair 不在「女性时尚穿搭」池里。
    // 只有用户手动点过 chip / 下拉，才把范围锁在他明确选中的那一池。
    if (a.pickerPool && (!a.pickerQ || a.pickerLocked)) qs.set('pool', a.pickerPool);
    // 切片只在锁定了单池时生效：跨池搜索时各池切片不同，硬套一个池的会把别的池筛空。
    const sel = asmSelectedFacets();
    if (qs.get('pool') && sel.length) qs.set('facets', sel.join(','));
    const data = await api.get('/api/pools/items?' + qs.toString());
    if (a.picking !== token) return;   // 已经在别的格了：丢弃
    a.entries = data.items || [];
    a.entriesTotal = data.total || 0;
  } catch (err) {
    if (a.picking !== token) return;
    a.entries = []; a.entriesTotal = 0;
    if (box) box.innerHTML = `<div class="hint err-text">条目加载失败：${esc(friendlyError(err))}</div>`;
    return;
  } finally {
    if (a.picking === token) a.entriesLoading = false;
  }
  // 只更新列表与计数，不重建输入框：否则打字时每次都失焦。
  // 自由值按钮跟着命中数变文案（没找到？/ 池里没有），也在这里同步。
  if (box) box.innerHTML = asmEntriesHtml();
  const freeSlot = $('.asm-free-slot');
  if (freeSlot) freeSlot.innerHTML = asmFreeRowHtml();
  const cnt = $('.asm-count');
  if (cnt) cnt.textContent = asmCountHtml();
}

/** 改某一格的状态（随机 / 关闭），并收起选择器。 */
export async function asmSetMode(mode) {
  const cfg = asmCurrentCfg();
  if (!cfg) return;
  const pk = state.assembly.picking;
  cfg.mode = mode;
  if (mode !== 'locked') {
    cfg.pick = '';
    cfg.free = '';
    cfg.tags = '';
    if (pk && pk.scope === 'scene' && pk.key === 'composition') {
      state.assembly.stageCam = { ...DEFAULT_CAMERA };
    }
  }
  state.assembly.picking = null;
  await refresh('draw');
}

/** 锁定到具体条目。锁角色时顺手按条目里的人数 tag 校正性别，避免 1girl + 男角色的冲突。 */
export async function asmPick(label, tags, free = false) {
  const cfg = asmCurrentCfg();
  if (!cfg) return;
  const pk = state.assembly.picking;
  cfg.mode = 'locked';
  // free = 用户手写的任意值：不进池子查，pick 留空（后端按 free 直接写 prompt）。
  // pick 与 free 必须互斥，否则「池里改了名」和「我手写的词」会混成一笔糊涂账。
  cfg.free = free ? String(label || '').trim() : '';
  cfg.pick = free ? '' : String(label || '');
  cfg.tags = free ? cfg.free : String(tags || '');
  if (pk && pk.scope === 'scene' && pk.key === 'composition') {
    state.assembly.stageCam = null;
  }
  if (pk && pk.scope === 'person' && pk.key === 'role') {
    const p = state.assembly.people.find((x) => x.uid === pk.uid);
    // 判断性别要看英文 tags：label 是中文（「艾比蓋兒·威廉斯 (旅行服)」），拿它匹配 1girl 永远匹配不到。
    // 这里必须用原始 tags——stripCountTags 恰好会把 1girl/1boy 剥掉。
    const hay = `${tags || ''} ${label || ''}`.toLowerCase();
    const girls = (hay.match(/\b\d*girls?\b/g) || []).length;
    const boys = (hay.match(/\b\d*boys?\b/g) || []).length;
    if (p && boys > girls) p.gender = 'male';
    else if (p && girls > boys) p.gender = 'female';
  }
  state.assembly.picking = null;
  await refresh('draw');
}

/** 将抽卡结果中的单个槽位锁回（或解锁）左侧装配面板，打通「抽中好词 → 固定收敛」飞轮。 */
export function applySlotLockToAssembly({ scope, key, personIdx = 0, pickName, tags, free = false }) {
  const a = state.assembly;
  if (!key) return { ok: false, locked: false, label: '' };
  let target = null;
  let person = null;
  if (scope === 'scene') {
    if (!a.scene[key]) return { ok: false, locked: false, label: '' };
    target = a.scene[key];
  } else {
    const pIdx = Math.max(0, Number(personIdx) || 0);
    while (a.people.length <= pIdx) a.people.push(makePerson(a.nextUid++));
    person = a.people[pIdx];
    if (!person.slots[key]) return { ok: false, locked: false, label: '' };
    target = person.slots[key];
  }
  const cleanPick = String(pickName || '').trim();
  const cleanTags = String(tags || cleanPick).trim();
  const alreadySame = target.mode === 'locked' && (
    (free && target.free === cleanTags) || (!free && target.pick === cleanPick)
  );
  if (alreadySame) {
    target.mode = 'random';
    target.pick = '';
    target.free = '';
    target.tags = '';
    if (scope === 'scene' && key === 'composition') {
      a.stageCam = { ...DEFAULT_CAMERA };
    }
    saveAssembly();
    return { ok: true, locked: false, label: cleanPick || cleanTags };
  }
  target.mode = 'locked';
  target.free = free ? cleanTags : '';
  target.pick = free ? '' : cleanPick;
  target.tags = cleanTags;
  if (scope === 'scene' && key === 'composition') {
    a.stageCam = null;
  }
  if (person && key === 'role') {
    const hay = `${cleanTags} ${cleanPick}`.toLowerCase();
    const girls = (hay.match(/\b\d*girls?\b|\bfemale\b/g) || []).length;
    const boys = (hay.match(/\b\d*boys?\b|\bmale\b/g) || []).length;
    if (boys > girls) person.gender = 'male';
    else if (girls > boys) person.gender = 'female';
  }
  saveAssembly();
  return { ok: true, locked: true, label: cleanPick || cleanTags };
}

/** 一键将整张结果卡的所有可映射部位采纳为左侧装配锁定底座（支持多人 P1/P2 分槽与性别同步）。 */
export function adoptDrawToAssembly(richItems) {
  const list = Array.isArray(richItems) ? richItems : [];
  const a = state.assembly;
  const filled = new Set();
  let count = 0;
  list.forEach((it) => {
    if (!it || !it.asmKey) return;
    const slotId = `${it.scope}:${it.scope === 'person' ? (it.personIdx || 0) : 0}:${it.asmKey}`;
    if (filled.has(slotId)) return;
    filled.add(slotId);
    let target = null;
    let person = null;
    if (it.scope === 'scene' && a.scene[it.asmKey]) {
      target = a.scene[it.asmKey];
    } else if (it.scope === 'person') {
      const pIdx = Math.max(0, Number(it.personIdx) || 0);
      while (a.people.length <= pIdx) a.people.push(makePerson(a.nextUid++));
      person = a.people[pIdx];
      target = person.slots[it.asmKey];
    }
    if (!target) return;
    target.mode = 'locked';
    target.free = it.free ? it.tags : '';
    target.pick = it.free ? '' : (it.pickName || it.tags);
    target.tags = it.tags;
    if (it.scope === 'scene' && it.asmKey === 'composition') {
      a.stageCam = null;
    }
    if (person && it.asmKey === 'role') {
      const hay = `${it.tags || ''} ${it.pickName || ''}`.toLowerCase();
      const girls = (hay.match(/\b\d*girls?\b|\bfemale\b/g) || []).length;
      const boys = (hay.match(/\b\d*boys?\b|\bmale\b/g) || []).length;
      if (boys > girls) person.gender = 'male';
      else if (girls > boys) person.gender = 'female';
    }
    count += 1;
  });
  saveAssembly();
  return count;
}

/** 装配状态随抽卡台一起持久化：刷新 / 切视图回来不用重配一遍两个人物。 */
export function saveAssembly() {
  const a = state.assembly;
  try {
    // 意群的 extra 已在 scene / people 对象里，无需单独存全局 extra
    sessionStorage.setItem(ASM_KEY, JSON.stringify({
      people: a.people, scene: a.scene, nextUid: a.nextUid, tab: a.tab,
      stageFocusUid: a.stageFocusUid, stageCam: a.stageCam,
    }));
  } catch (_) { /* 配额满或隐私模式：装配只是丢一次配置，不影响抽卡 */ }
}

export function restoreAssembly() {
  try {
    const raw = sessionStorage.getItem(ASM_KEY);
    if (!raw) return;
    const saved = JSON.parse(raw);
    if (!saved || !Array.isArray(saved.people)) return;
    const people = saved.people.filter((p) => p && p.uid && p.slots);
    state.assembly.people = people;
    // 用 makeScene() 打底再合并：老版本存的场景可能缺格，缺的按默认补上
    state.assembly.scene = { ...makeScene(), ...(saved.scene || {}) };
    state.assembly.nextUid = Number(saved.nextUid)
      || (people.reduce((m, p) => Math.max(m, Number(p.uid) || 0), 0) + 1);
    state.assembly.tab = saved.tab === 'scene' ? 'scene' : 'people';
    if (saved.stageFocusUid) state.assembly.stageFocusUid = Number(saved.stageFocusUid);
    if (saved.stageCam && typeof saved.stageCam === 'object') state.assembly.stageCam = saved.stageCam;
    // 老会话的全局 extra 迁移到场景意群，避免升级后自定义词凭空消失
    const legacy = String(saved.extra || '').trim();
    if (legacy && !state.assembly.scene.extra) state.assembly.scene.extra = legacy;
  } catch (_) { /* 坏数据忽略，用默认单人 */ }
}

// ---- 供 app.js 事件委派调用的输入入口 ----

/** 池筛选输入：只重画 chip 行 + 下拉，不碰外层输入框（否则每敲一字就失焦）。 */
export function asmPoolQInput(t) {
  state.assembly.pickerPoolQ = t.value;
  refreshAsmPools();
}

/** 装配选择器搜索输入：防抖后只刷新条目列表，不动输入框本身。 */
export function asmQueryInput(t) {
  state.assembly.pickerQ = t.value;
  clearTimeout(asmTimer);
  asmTimer = setTimeout(() => asmLoadEntries(), 280);
}

/** 回车立刻搜，不等防抖：`black h` + Enter = 直接看到 black hair。 */
export function asmSearchNow(t) {
  clearTimeout(asmTimer);
  state.assembly.pickerQ = t.value;
  asmLoadEntries();
}

/** 下拉选池与点 chip 同一语义：明确选了池就锁住，选「全部」解锁恢复跨池。 */
export async function asmPoolChange(t) {
  const a = state.assembly;
  a.pickerPool = t.value;
  a.pickerLocked = !!t.value;
  asmSetSlotPool(a.pickerPool);   // 与 chip 一致：范围记到格子上，不只是这一次浏览
  a.facetGroups = [];             // 换池先清空，否则会闪一下上一池的切片
  await refresh('draw');          // 下拉选中值、chip 高亮、格子上的池名一起对齐
  await asmLoadFacets();
  asmLoadEntries();
}

let asmTimer = null;

// ---- 动作注册表：data-act → 处理器（app.js 事件委派调用）----
export const actions = {
  'asm-tab': async (btn) => {
    state.assembly.tab = btn.dataset.v; await refresh('draw');
  },
  'asm-add': async () => {
    const a = state.assembly;
    a.people.push(makePerson(a.nextUid++));
    a.tab = 'people';
    await refresh('draw');
  },
  'asm-del': async (btn) => {
    const a = state.assembly;
    a.people = a.people.filter((p) => p.uid !== Number(btn.dataset.uid));
    a.picking = null;
    await refresh('draw');
  },
  'asm-copy': async (btn) => {
    const a = state.assembly;
    const src = a.people.find((p) => p.uid === Number(btn.dataset.uid));
    if (src) {
      const clone = makePerson(a.nextUid++, src.gender);
      clone.slots = JSON.parse(JSON.stringify(src.slots));
      a.people.push(clone);
    }
    await refresh('draw');
  },
  'asm-gender': async (btn) => {
    const p = state.assembly.people.find((x) => x.uid === Number(btn.dataset.uid));
    if (p) p.gender = btn.dataset.v;
    await refresh('draw');
  },
  'asm-open': async (btn) => {
    await asmOpenPicker(btn.dataset.scope, Number(btn.dataset.uid) || undefined,
      btn.dataset.key);
  },
  'asm-pick-pool': async (btn) => {
    await asmPickPool(btn.dataset.v);
  },
  'asm-facet': async (btn) => {
    await asmToggleFacet(btn.dataset.v);
  },
  'asm-close': async () => {
    state.assembly.picking = null; await refresh('draw');
  },
  'asm-portrait': async (btn) => {
    // 有历史图 → 进概念详情页看全部（对比「这次出的像不像」）；还没图 → 直接开角色格
    const keys = String(btn.dataset.portrait || '').split(',').filter(Boolean);
    const hit = keys.find((k) => state.portraits[k] && state.portraits[k].found);
    if (hit) { location.hash = '#/concept/' + encodeURIComponent(hit); return; }
    await asmOpenPicker('person', Number(btn.dataset.uid) || undefined, 'role');
  },
  'asm-mode': async (btn) => {
    await asmSetMode(btn.dataset.v);
  },
  'asm-pick': async (btn) => {
    await asmPick(btn.dataset.label, btn.dataset.tags);
          // 手填值：同一套锁定逻辑，只是 tags 不来自池子
  },
  'asm-free': async (btn) => {
    await asmPick(btn.dataset.v, btn.dataset.v, true);
  },
  's3d-toggle': async () => {
    state.form.stage3dMode = state.form.stage3dMode === false;
    persistForm(state);
    await refresh('draw');
  },
  's3d-wide': async () => {
    state.form.stage3dWide = !state.form.stage3dWide;
    persistForm(state);
    await refresh('draw');
  },
  's3d-focus-p': async (btn) => {
    state.assembly.stageFocusUid = Number(btn.dataset.uid) || 0;
    await refresh('draw');
  },
  's3d-cam': async (btn) => {
    const p = btn.dataset.preset || '';
    if (p === 'unlock') {
      const comp = state.assembly.scene.composition;
      if (comp) {
        comp.mode = 'off';
        comp.pick = '';
        comp.free = '';
        comp.tags = '';
      }
      state.assembly.stageCam = { ...DEFAULT_CAMERA };
      saveAssembly();
      await refresh('draw');
      return;
    }
    const presetMap = {
      front: { yawDeg: 0, pitchDeg: 6 },
      q34: { yawDeg: 36, pitchDeg: 8 },
      back: { yawDeg: 138, pitchDeg: 8 },
      above: { pitchDeg: 30 },
      below: { pitchDeg: -24 },
      closeup: { dist: 21 },
      full: { dist: 56 },
      fov: 'fov-cycle',
      dutch: 'dutch-toggle',
      reset: 'reset',
    };
    if (presetMap[p]) setStage3DCameraPreset(presetMap[p]);
  },
};
