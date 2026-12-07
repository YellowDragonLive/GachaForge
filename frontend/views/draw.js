import { api } from '../api.js';
import { cut, esc, slotChips } from '../detail.js';
import { LAST_SESSION_KEY, persistForm, restoreForm as restoreFormState } from '../state.js';
import { state } from '../store.js';
import {
  assemblyIsEmpty, assemblyToDefinition, conceptStripHtml,
  extractDrawRich, filterChipsHtml, makePerson, makeScene,
  quickFilterHtml, ratingStarsHtml, splitTags,
} from '../widgets.js';
import { refresh } from '../core/router.js';
import { $, done, fail, num, view } from '../core/ui.js';
import {
  adoptDrawToAssembly, applySlotLockToAssembly,
  asmSummaryText, assemblyPanelHtml, saveAssembly,
} from '../features/assembly.js';
import { loadPortraits } from '../features/covers.js';
import { commitAssemblyDrafts } from '../features/vocab.js';
import { filterHintBoxHtml, filterPaneHtml, updateFilterHint } from '../features/filter.js';
import {
  SAMPLERS, SCHEDULERS, ckptPoolKey, modelExtraFields,
  profileDraft, tuningBody, tuningWorkflowHtml,
} from '../features/generation.js';
import { applyLiveCameraToWorkspace } from '../stage3d/stage_panel.js';
import { detachStage3DBeforeSwap, mountAndSyncStage3D } from '../stage3d/stage_runtime.js';

// 抽卡台视图：一套结构化抽卡底座 × 三种创作意图透镜（寻找灵感 / 探索画风 / 服装搭配）。
// 切换透镜共享同一批 state.draws 与 state.assembly 锁定状态，零跳页、零丢卡。

const LENS_MODES = ['inspire', 'style', 'outfit'];

const STYLE_FEEL_CHIPS = [
  '深蓝逆光厚涂', '萌系透明水彩', '韩式水光肌CG', '现代利落赛璐珞', '古典铜版排线',
];

/** 结果卡展示用的 prompt：优先这次生成真正用的完整词（含预设正/负前缀），
 *  没有 Job（还没生成）时才回落抽卡原文。 */
export function promptForDraw(d) {
  return state.drawPrompts?.[d.id]?.prompt || d.prompt;
}

/** 判断结果卡某个富语义词条当前是否已被锁定在左侧装配面板。 */
function isEntryLockedInAsm(entry) {
  if (!entry || !entry.asmKey) return false;
  const a = state.assembly;
  const pIdx = Math.max(0, Number(entry.personIdx) || 0);
  const cfg = entry.scope === 'scene'
    ? a.scene?.[entry.asmKey]
    : a.people?.[pIdx]?.slots?.[entry.asmKey];
  if (!cfg || cfg.mode !== 'locked') return false;
  if (entry.free) return String(cfg.free || '').trim() === String(entry.tags || '').trim();
  return String(cfg.pick || '').trim() === String(entry.pickName || '').trim();
}

// ---------------- 抽卡台主框架 ----------------
export function drawForm() {
  const f = state.form;
  const mode = ['pool', 'concept', 'feel'].includes(f.filterMode) ? f.filterMode : 'pool';
  const lens = LENS_MODES.includes(f.drawLens) ? f.drawLens : 'inspire';
  const sel = (a, b) => String(a ?? '') === String(b ?? '') ? 'selected' : '';
  const recipeOpts = state.recipes.map((r) =>
    `<option value="${r.id}" ${sel(r.id, f.recipe_id)}>${esc(r.name)}</option>`).join('');
  const profileOpts = state.profiles.map((p) =>
    `<option value="${p.id}" ${sel(p.id, f.gen_profile_id)}>${esc(p.name)} · ${esc(p.checkpoint || '未设模型')}</option>`).join('');

  const s3dAttr = f.stage3dMode === false ? 'off' : (f.stage3dWide ? 'wide' : 'on');
  return `<div class="draw-shell" data-lens="${lens}" data-stage3d="${s3dAttr}">
    <aside class="draw-side">
    <div class="panel">
      <div class="draw-cta-top">
        <div class="row">
          <button class="btn primary" style="flex:1" data-act="draw-and-gen">抽卡并生图</button>
          <button class="btn" data-act="draw">只抽卡</button>
        </div>
        <div class="row" style="margin-top:8px">
          <div class="field"><span>连抽数</span><input type="number" id="dPulls" value="${esc(f.pulls)}" min="1" max="50"></div>
          <div class="field"><span>种子</span><input type="number" id="dSeed" value="${esc(f.seed)}" placeholder="留空随机"></div>
          <input type="hidden" id="dCount" value="1">
        </div>
      </div>
      <div class="panel-head" style="margin-top:12px"><h2>装配</h2>
        <span class="sub">${asmSummaryText()}</span></div>
      ${assemblyPanelHtml()}
      <details class="asm-alternate"${state.altOpen ? ' open' : ''}>
        <summary>改用配方抽卡 · 保留原有配方与过滤</summary>
        <div class="field" style="margin-top:10px"><span>配方</span><select id="dRecipe"><option value="" ${sel('', f.recipe_id)}>（不用配方 · 全池随机）</option>${recipeOpts}</select></div>
        <div class="field picker" style="margin-top:12px">
          <span>过滤 · 点选即可，无需打字</span>
          <div class="filter-tabs">
            <button type="button" class="chip hot${mode === 'pool' ? ' on' : ''}"
              data-act="filter-mode" data-v="pool">按池 / tag</button>
            <button type="button" class="chip hot${mode === 'concept' ? ' on' : ''}"
              data-act="filter-mode" data-v="concept">看图选概念</button>
            <button type="button" class="chip hot${mode === 'feel' ? ' on' : ''}"
              data-act="filter-mode" data-v="feel">一句话找画师</button>
          </div>
          ${filterPaneHtml(mode)}
          <div class="filter-chips" id="filterChips">${filterChipsHtml(f.filter)}</div>
          <div id="filterHintBox">${filterHintBoxHtml()}</div>
          <div class="row" style="margin-top:6px">
            <button class="btn small" data-act="filter-clear">清空条件</button>
            <span class="hint">已选条件在上方，点 × 删除</span>
          </div>
          <details class="advanced">
            <summary>高级：手动编辑过滤表达式 / 查看当前值</summary>
            <input type="text" id="dFilter" value="${esc(f.filter)}" placeholder="留空 = 全部卡池"
              data-suggest="filter" data-suggest-append autocomplete="off" spellcheck="false">
            <div class="hint">写法：<code>角色:fate</code> 只筛角色池；裸 <code>fate</code> 会筛掉所有不含它的池。填了过滤会<b>临时覆盖</b>配方槽位里的 filter。</div>
          </details>
        </div>
      </details>
      <div class="field" style="margin-top:10px"><span>生成参数预设</span>
        <div class="row">
          <select id="dProfile" style="flex:1;min-width:120px"><option value="" ${sel('', f.gen_profile_id)}>（跟随配方 / 默认）</option>${profileOpts}</select>
          <button class="btn small" data-act="tune-open">${state.tuning ? '收起调参' : '调参'}</button>
        </div>
        ${state.tuning ? tuningHtml() : ''}
      </div>
      ${assemblyIsEmpty(state.assembly) ? `<p class="hint warn-text" style="margin:8px 0 0">
        装配全是「关闭」：这一抽会${state.form.recipe_id ? '按所选配方' : '从全部卡池随机'}执行。
        想控制内容，点部位选词，或在右栏抽到的卡片上点「🔒 锁回」。</p>` : ''}
      <div class="row" style="margin-top:8px">
        <button class="btn small" data-act="gen-all" ${state.draws.length ? '' : 'disabled'}>本批全部生图</button>
        ${state.draws.length ? '<button class="btn small" data-act="draw-clear">清空结果</button>' : ''}
      </div>
      <p class="hint" style="margin-bottom:0">人数 = 人物卡张数；锁定的格子每抽都不变，随机格每次重摇。同种子可复现。</p>
    </div>
    </aside>
    <section class="draw-main">
      ${lensHeaderHtml(lens)}
      ${state.warnings.length ? `<div class="panel warn-panel" style="margin-bottom:12px"><b>本次抽卡提示</b>
        ${state.warnings.map((w) => `<div class="hint warn-text" style="margin-top:6px">${esc(w)}</div>`).join('')}</div>` : ''}
      ${drawStageByLensHtml(lens)}
    </section>
  </div>`;
}

// ---------------- 三种抽卡意图透镜：顶栏与分舞台 ----------------
function lensHeaderHtml(lens) {
  const f = state.form;
  const tab = (key, icon, title, desc) => `<button type="button"
    class="lens-tab${lens === key ? ' on' : ''}" data-act="draw-lens" data-v="${key}">
    <span class="lens-tab-t">${icon} ${esc(title)}</span>
    <span class="lens-tab-sub">${esc(desc)}</span>
  </button>`;
  return `<div class="lens-bar">
    <div class="lens-tabs" role="tablist" aria-label="抽卡意图模式">
      ${tab('inspire', '💡', '寻找灵感', '多列联系表横评 · 词序防串色 · 五官同步放大')}
      ${tab('style', '🎨', '探索画风', '暗房高饱和图鉴 · 语义搜画师 · 3D翻面查防崩权重')}
      ${tab('outfit', '👗', '服装搭配', '单人巨幅试衣间 · 参考立绘对照 · 逐部位单摇换装')}
    </div>
    <div class="lens-tools">
      <button type="button" class="chip hot${f.bgTail !== false ? ' on' : ''}" data-act="toggle-bgtail"
        title="开启后将背景词排到人物与画师之后，防止背景色彩污染角色衣服">
        ⇄ 词序：${f.bgTail !== false ? '背景置尾防串色 ✓' : '场景前置'}
      </button>
      ${lens === 'inspire' ? `<button type="button" class="chip hot${f.roiZoom ? ' on' : ''}" data-act="toggle-roi"
        title="将所有卡片画面同步放大聚焦至上半身/五官区域，一眼对比面部笔触">
        🔍 ${f.roiZoom ? '五官细节放大中 (2.1x)' : '五官同步放大'}
      </button>` : ''}
      ${lens === 'outfit' ? `<button type="button" class="chip hot${f.compareRef ? ' on' : ''}" data-act="toggle-ref"
        title="将人工挑选的角色参考立绘与本抽画面左右并排比对">
        🌓 ${f.compareRef ? '参考立绘并排对照 ✓' : '对照参考立绘'}
      </button>` : ''}
      <button type="button" class="chip hot" data-act="matrix-artists"
        title="保持当前锁定人设与同一随机种子不变，自动抽取 4 位不同画师并排对照">
        ⊞ 锁设定横评 4 画师
      </button>
    </div>
  </div>`;
}

function drawStageByLensHtml(lens) {
  if (lens === 'style') return renderStyleDarkroom();
  if (lens === 'outfit') return renderOutfitWardrobe();
  return renderInspireMatrix();
}

/** 透镜 A（寻找灵感）：多列并排联系表 + 结构化双语槽位直锁/单摇 + 整列采纳 */
function renderInspireMatrix() {
  if (!state.draws.length) {
    return `<div class="panel empty-stage">
      <div class="loading">
        <b>💡 灵感横评矩阵已就绪</b><br>
        点左侧「抽卡并生图」自由碰撞，或点右上角「⊞ 锁设定横评 4 画师」用同一套人设与种子并排对比 4 种画风。
      </div>
    </div>`;
  }
  return `<div class="panel-head"><h2>灵感联系表 · ${state.draws.length} 抽</h2>
    <span class="sub">会话 #${state.session?.session_id ?? '-'} · seed ${esc(state.session?.seed ?? '随机')} · 点任意词条可单换或锁回左栏</span></div>
    <div class="cards inspire-grid">${state.draws.map(drawCard).join('')}</div>`;
}

/** 透镜 B（探索画风）：深空暗房展厅 + 顶置语义找画师直通车 + 3:4 3D 翻面研判收藏卡 */
function renderStyleDarkroom() {
  const lockedArtist = state.assembly.scene?.artist?.mode === 'locked'
    ? (state.assembly.scene.artist.pick || state.assembly.scene.artist.free) : '';
  const semItems = (state.semantics.items || []).slice(0, 8);
  const feelChips = STYLE_FEEL_CHIPS.map((x) =>
    `<button type="button" class="dk-chip" data-act="style-feel-go" data-v="${esc(x)}">${esc(x)}</button>`).join('');
  const artistStrip = semItems.length ? `<div class="dk-artist-strip">
    ${semItems.map((a) => {
      const on = lockedArtist && lockedArtist.toLowerCase() === String(a.name || '').toLowerCase();
      const thumb = a.thumb_url && String(a.thumb_url).startsWith('/api/') ? a.thumb_url : '';
      return `<button type="button" class="dk-artist-pill${on ? ' on' : ''}"
        data-act="style-pick-artist" data-v="${esc(a.name)}"
        ${thumb ? `data-thumb-url="${esc(thumb)}" data-thumb-name="${esc(a.name)}"` : ''}
        title="点一下将「${esc(a.name)}」锁入场景画师格（悬停看风格样图）">
        ${a.core ? '<span class="dk-core">🌟</span>' : ''}
        <span class="dk-aname">${esc(cut(a.name, 20))}</span>
        ${a.weight ? `<i class="dk-aw">${esc(a.weight)}</i>` : ''}
      </button>`;
    }).join('')}
  </div>` : '';

  return `<div class="darkroom-wrap">
    <div class="dk-bar">
      <div class="dk-bar-top">
        <span class="dk-title">🎨 画风暗房 · 100% 原色还原</span>
        ${lockedArtist ? `<span class="dk-locked-badge">当前锁定画师：${esc(lockedArtist)}</span>` : '<span class="dk-sub">未锁定画师 · 悬停下方精选画师看样图，点选即锁</span>'}
      </div>
      <div class="dk-search-row">
        <input type="text" id="styleFeelQ" value="${esc(state.semantics.q || '')}"
          data-free-text placeholder="输入想要的画风感觉：如「厚涂暗色调逆光」「萌系水彩治愈」…">
        <button type="button" class="dk-btn" data-act="style-feel-go" data-v="">搜画师</button>
        <div class="dk-feels">${feelChips}</div>
      </div>
      ${artistStrip}
    </div>
    ${state.draws.length ? `<div class="tcg-grid">${state.draws.map(styleFlipCardHtml).join('')}</div>` :
      `<div class="dk-empty">点「⊞ 锁设定横评 4 画师」或「抽卡并生图」，3:4 收藏级画风卡将在此揭晓（支持 3D 翻面查看权重与避坑指南）。</div>`}
  </div>`;
}

function styleFlipCardHtml(d) {
  const st = questState(d);
  const no = String(d.idx ?? 1).padStart(2, '0');
  const flipped = !!state.flippedCards[d.id];
  const rich = extractDrawRich(d.detail);
  const art = rich.artistMedia;
  const info = art?.artistInfo || {};
  const artistName = info.name || art?.pickName || '未指定特定画师';
  const genre = [info.alias_cn, info.genre].filter(Boolean).join(' · ')
    || (info.styles_cn || []).slice(0, 3).join(' / ') || '默认底模画风';
  const weight = info.weight || '0.85 - 1.0';
  const tips = info.tips || info.description || '';
  const quickSlots = rich.items.filter((x) => ['role', 'artist', 'outfit', 'style'].includes(x.asmKey)).slice(0, 4);

  return `<article class="quest tcg-quest${flipped ? ' is-flipped' : ''}" data-card="${d.id}" data-status="${st.key}">
    <div class="tcg-inner">
      <div class="tcg-face tcg-front">
        <header class="quest-head dk-quest-head">
          <span class="quest-badge">${esc(no)}</span>
          <div class="quest-title">
            <b>${info.core ? '🌟 ' : ''}${esc(cut(artistName, 24))}</b>
            <span class="quest-sub">${esc(cut(genre, 28))} · seed ${esc(d.seed ?? '随机')}</span>
          </div>
          <span class="quest-flag" data-flag-for="${d.id}">${esc(st.text)}</span>
          <button type="button" class="dk-flip-btn" data-act="card-flip" data-id="${d.id}" title="翻到背面看推荐权重、避坑指南与完整 Prompt">↻ 翻面</button>
        </header>
        <div class="card-state dk-card-state" data-state-for="${d.id}">${drawStateHtml(d)}</div>
        <div class="dk-front-slots">
          ${quickSlots.map((it) => richSlotPillHtml(d.id, it, true)).join('')}
        </div>
      </div>
      <div class="tcg-face tcg-back">
        <div class="dk-back-head">
          <div>
            <div class="dk-back-title">${info.core ? '🌟 核心馆藏 · ' : '🎨 画师研判 · '}${esc(artistName)}</div>
            <div class="dk-back-sub">${esc(genre)}</div>
          </div>
          <button type="button" class="dk-flip-btn" data-act="card-flip" data-id="${d.id}">↺ 回正面</button>
        </div>
        <div class="dk-weight-box">
          <div class="dk-weight-row"><span>推荐调参权重</span><code>${esc(weight)}</code></div>
          <div class="dk-weight-bar"><i></i></div>
        </div>
        ${tips ? `<div class="dk-tips-box${/过拟合|崩|限制|高危/.test(tips) ? ' is-warn' : ''}">
          <b>${/过拟合|崩|限制|高危/.test(tips) ? '⚠️ AI 避坑与过拟合指南：' : '💡 画风特征研判：'}</b>
          <div>${esc(tips)}</div>
        </div>` : `<div class="dk-tips-box">
          <b>💡 调参建议：</b>未检出强过拟合记录，建议按标准权重出图；混搭多位画师时总权重控制在 1.2 以内。
        </div>`}
        <details class="card-prompt dk-prompt" open>
          <summary>prompt 快照 · ${esc(cut(promptForDraw(d), 38))}</summary>
          <textarea data-prompt="${d.id}" id="prompt_${d.id}">${esc(promptForDraw(d))}</textarea>
        </details>
        <footer class="quest-foot">
          <button class="btn small" data-act="copy" data-id="${d.id}">复制 prompt</button>
          <button class="btn small" data-act="adopt-draw" data-id="${d.id}">采纳整卡</button>
          <button class="btn small" data-act="gen-one" data-id="${d.id}" data-force="1">${st.key === 'done' ? '再抽一版' : '生成此图'}</button>
        </footer>
      </div>
    </div>
  </article>`;
}

/** 透镜 C（服装搭配）：顶部胶片缩略抽卡带 + 左巨幅对照舞台 + 右 RPG 角色双语试衣清单 */
function renderOutfitWardrobe() {
  if (!state.draws.length) {
    return `<div class="panel empty-stage">
      <div class="loading">
        <b>👗 角色服装试衣间已就绪</b><br>
        在左栏锁定一个角色并打开「衣着 / 发型 / 动作」随机，抽出的穿搭将在此以大画幅立绘对照模式呈现，支持逐部位单摇换装。
      </div>
    </div>`;
  }
  const idx = Math.max(0, Math.min(state.draws.length - 1, Number(state.selectedDrawIdx) || 0));
  const d = state.draws[idx];
  const st = questState(d);
  const no = String(d.idx ?? 1).padStart(2, '0');
  const rich = extractDrawRich(d.detail);
  const refUrl = rich.roleMedia?.thumbUrl || '';
  const showRef = !!state.form.compareRef && !!refUrl;
  const conflicts = Array.isArray(d.conflicts) ? d.conflicts : [];

  const strip = state.draws.map((item, i) => {
    const itemRich = extractDrawRich(item.detail);
    const imgs = state.drawImages[item.id] || [];
    const thumb = imgs.length ? `/api/images/${imgs[0].id}/thumb`
      : (itemRich.roleMedia?.thumbUrl || itemRich.artistMedia?.thumbUrl || '');
    const hasCf = Array.isArray(item.conflicts) && item.conflicts.length > 0;
    const outfitEntry = itemRich.items.find((x) => x.asmKey === 'outfit') || itemRich.items[0];
    return `<button type="button" class="film-item${i === idx ? ' on' : ''}" data-act="select-draw" data-idx="${i}">
      ${thumb ? `<img src="${esc(thumb)}" alt="第 ${item.idx} 抽缩略" loading="lazy">`
        : `<span class="film-placeholder">#${String(item.idx ?? i + 1).padStart(2, '0')}</span>`}
      <span class="film-meta"><b>#${String(item.idx ?? i + 1).padStart(2, '0')}</b> ${esc(cut(outfitEntry?.primary || '待定穿搭', 10))}</span>
      ${hasCf ? '<i class="film-warn" title="存在性别计数冲突">!</i>' : ''}
    </button>`;
  }).join('');

  return `<div class="wardrobe-wrap">
    <div class="filmstrip" role="listbox" aria-label="本批穿搭抽卡胶片带">${strip}</div>
    <article class="quest wardrobe-quest" data-card="${d.id}" data-status="${st.key}">
      <header class="quest-head">
        <span class="quest-badge">${esc(no)}</span>
        <div class="quest-title">
          <b>焦点试衣间 · 第 ${esc(d.idx ?? '?')} 套搭配</b>
          <span class="quest-sub">会话 #${state.session?.session_id ?? '-'} · seed ${esc(d.seed ?? '随机')} · 支持键盘 ← → 切换套装</span>
        </div>
        <span class="quest-flag" data-flag-for="${d.id}">${esc(st.text)}</span>
      </header>
      <div class="wardrobe-grid">
        <div class="wardrobe-stage${showRef ? ' has-ref' : ''}">
          ${showRef ? `<div class="ref-pane">
            <img src="${esc(refUrl)}" alt="角色标准参考立绘" loading="lazy">
            <span class="ref-cap">人工挑选参考立绘 · ${esc(cut(rich.roleMedia?.primary || '角色', 18))}</span>
          </div>` : ''}
          <div class="card-state wardrobe-main-state" data-state-for="${d.id}">${drawStateHtml(d)}</div>
          ${state.form.compareRef && !refUrl ? `<div class="hint" style="margin-top:6px">当前角色暂无冷启动参考立绘（锁定 zh_TW / wai_characters 角色即可并排对照）。</div>` : ''}
        </div>
        <div class="wardrobe-loadout">
          ${conflicts.map((cf) => `<div class="conflict-banner">
            <span>⚠️ ${esc(cf.message)}</span>
            <button type="button" class="btn small primary" data-act="fix-gender"
              data-gender="${esc(cf.expected_gender)}">一键改为 ${cf.expected_gender === 'male' ? '男 (1boy)' : '女 (1girl)'}</button>
          </div>`).join('')}
          <div class="wardrobe-sec-head">
            <span>双语部位穿搭单（点 🎲 保持其余不变单换此件 · 点 🔒 锁回纸娃娃）</span>
            <button type="button" class="btn small" data-act="adopt-draw" data-id="${d.id}">整套锁回左栏</button>
          </div>
          <div class="wardrobe-slots">
            ${rich.items.length
              ? rich.items.map((it) => wardrobeSlotRowHtml(d.id, it)).join('')
              : '<div class="hint">本抽仅包含基础固定词，请在左栏打开角色/衣着/发型等槽位</div>'}
          </div>
          <details class="card-prompt" style="margin-top:10px">
            <summary>prompt 快照 · ${esc(cut(promptForDraw(d), 52))}</summary>
            <textarea data-prompt="${d.id}" id="prompt_${d.id}">${esc(promptForDraw(d))}</textarea>
            <div class="hint">完整编译提示词（含预设正/负前缀）；编辑框内文本仅用于复制。</div>
          </details>
          <div class="quest-loadout" style="margin-top:8px">
            <span class="quest-loadout-k">关联概念代表图（悬停查看历史出图）</span>
            ${conceptStripHtml(d.detail, state.conceptThumbMap)}
          </div>
          <footer class="quest-foot" style="margin-top:10px">
            <button class="btn small" data-act="copy" data-id="${d.id}">复制 prompt</button>
            <button class="btn small primary" data-act="gen-one" data-id="${d.id}"
              data-force="1">${st.key === 'done' ? '同词再出一版' : '生成这套立绘'}</button>
          </footer>
        </div>
      </div>
    </article>
  </div>`;
}

function wardrobeSlotRowHtml(drawId, it) {
  const locked = isEntryLockedInAsm(it);
  const canLock = !!it.asmKey;
  return `<div class="wd-row${locked ? ' is-locked' : ''}">
    <div class="wd-main">
      <div class="wd-title">
        <span class="wd-kind">${esc(it.shortLabel)}</span>
        <b>${esc(cut(it.primary, 36))}</b>
        ${it.tailPlaced ? '<span class="wd-badge">置尾防串色</span>' : ''}
      </div>
      <div class="wd-sub">
        ${it.secondary ? `<code>${esc(cut(it.secondary, 54))}</code>` : ''}
        ${it.pool ? `<span>来源：${esc(cut(it.pool, 24))}</span>` : ''}
      </div>
    </div>
    <div class="wd-ops">
      ${canLock ? `<button type="button" class="btn small" data-act="slot-reroll"
        data-draw="${drawId}" data-idx="${it.idx}" title="保持本套其余部位全部锁定，仅重新随机抽取这一格并生成新搭配卡">🎲 单换</button>
      <button type="button" class="btn small${locked ? ' primary' : ''}" data-act="slot-lock"
        data-draw="${drawId}" data-idx="${it.idx}" title="${locked ? '已在左栏锁定，点此恢复随机' : '将此词条锁回左侧纸娃娃对应部位'}">${locked ? '🔒 已锁' : '锁回'}</button>` : ''}
    </div>
  </div>`;
}

function richSlotPillHtml(drawId, it, dark = false) {
  const locked = isEntryLockedInAsm(it);
  const canLock = !!it.asmKey;
  return `<div class="rich-slot${locked ? ' is-locked' : ''}${dark ? ' is-dark' : ''}"
    title="${esc([it.primary, it.secondary, it.pool ? '池: ' + it.pool : ''].filter(Boolean).join(' · '))}">
    <span class="rs-k">${esc(it.shortLabel)}</span>
    <span class="rs-v">${esc(cut(it.primary, 22))}</span>
    ${canLock ? `<span class="rs-ops">
      <button type="button" data-act="slot-reroll" data-draw="${drawId}" data-idx="${it.idx}" title="仅重摇此部位产生变体">🎲</button>
      <button type="button" data-act="slot-lock" data-draw="${drawId}" data-idx="${it.idx}" title="${locked ? '点击解除左栏锁定' : '锁回左栏装配台'}">${locked ? '锁' : '🔒'}</button>
    </span>` : ''}
  </div>`;
}

// ---------------- 参数预设就地调参 ----------------
export async function switchTuneWorkflow(name) {
  const t = state.tuneDraft || {};
  const prev = t.workflow;
  const keep = tuningBody(state);
  Object.assign(t, keep);
  const memo = t.wfMemo || (t.wfMemo = {});
  const changed = prev && prev !== name;
  if (changed) {
    memo[prev] = { checkpoint: keep.checkpoint, clip: keep.clip, vae: keep.vae,
                   steps: keep.steps, cfg: keep.cfg };
  }
  const saved = memo[name] || {};
  const def = (state.config?.workflow_specs || []).find((w) => w.name === name)?.defaults || {};
  t.workflow = name;
  t.checkpoint = saved.checkpoint ?? def.CKPT ?? '';
  t.clip = saved.clip ?? def.CLIP ?? '';
  t.vae = saved.vae ?? def.VAE ?? '';
  t.steps = saved.steps ?? (Number(def.STEPS) || t.steps);
  t.cfg = saved.cfg ?? (Number.isFinite(Number(def.CFG)) ? Number(def.CFG) : t.cfg);
  if (changed) t.loras = [];
  await renderDraw();
}

export async function openTuning() {
  if (state.tuning) { state.tuning = false; await renderDraw(); return; }
  if (!Array.isArray(state.models?.checkpoints) || !Array.isArray(state.models?.unet)) {
    try { state.models = await api.get('/api/comfy/models'); } catch (_) { /* 离线时退回手填值 */ }
  }
  state.tuneDraft = profileDraft(state);
  state.tuning = true;
  await renderDraw();
}

export function tuningHtml() {
  const t = state.tuneDraft || {};
  const cks = state.models[ckptPoolKey(state, t.workflow)] || [];
  const ckOpts = (cks.length ? cks : (t.checkpoint ? [t.checkpoint] : []))
    .map((m) => `<option value="${esc(m)}" ${m === t.checkpoint ? 'selected' : ''}>${esc(m)}</option>`)
    .join('');
  const opt = (list, cur) => list.map((v) =>
    `<option value="${esc(v)}" ${v === cur ? 'selected' : ''}>${esc(v)}</option>`).join('');
  return `<div class="tune-box">
    <div class="field"><span>保存为预设名</span>
      <input type="text" id="tName" value="${esc(t.name || '默认参数')}"
        data-suggest="profile" autocomplete="off"></div>
    ${tuningWorkflowHtml(state, t.workflow)}
    ${modelExtraFields(state, t.workflow, t)}
    <div class="field" style="margin-top:8px"><span>checkpoint</span>
      <div class="row">
        ${quickFilterHtml('tCheckpoint', '筛选 checkpoint', { width: 180 })}
        <select id="tCheckpoint" style="flex:1;min-width:180px">${ckOpts || '<option value="">（未读到模型列表，可先去设置页刷新）</option>'}</select>
      </div></div>
    <div class="row" style="margin-top:8px">
      <div class="field"><span>步数</span><input type="number" id="tSteps" value="${esc(t.steps)}" min="1" max="150"></div>
      <div class="field"><span>CFG</span><input type="number" id="tCfg" value="${esc(t.cfg)}" step="0.5" min="0" max="30"></div>
    </div>
    <div class="row" style="margin-top:8px">
      <div class="field"><span>宽</span><input type="number" id="tWidth" value="${esc(t.width)}" min="64" max="4096"></div>
      <div class="field"><span>高</span><input type="number" id="tHeight" value="${esc(t.height)}" min="64" max="4096"></div>
    </div>
    <div class="field" style="margin-top:8px"><span>采样器</span>
      <select id="tSampler">${opt(SAMPLERS, t.sampler)}</select></div>
    <div class="field" style="margin-top:8px"><span>调度器</span>
      <select id="tScheduler">${opt(SCHEDULERS, t.scheduler)}</select></div>
    <div class="field" style="margin-top:8px"><span>正向提示词（预设级固定前缀，可改）</span>
      <textarea id="tPositive" style="min-height:58px"
        placeholder="solo, 1girl, upper body, ...">${esc(t.positive || '')}</textarea></div>
    <div class="field" style="margin-top:8px"><span>负向提示词（预设级，可清空）</span>
      <textarea id="tNegative" style="min-height:48px">${esc(t.negative || '')}</textarea></div>
    <div class="hint">两段提示词都属于这个预设：保存并应用后，下一次抽卡/重跑按新词生成。
      LoRA 仍在「设置」里调；当前已启用 ${(t.loras || []).length} 个。</div>
    <div class="row" style="margin-top:8px">
      <button class="btn small primary" data-act="tune-save">保存并应用</button>
    </div>
  </div>`;
}

export async function saveTuning() {
  const body = tuningBody(state);
  const saved = await api.post('/api/gen-profiles', body);
  state.profiles = await api.get('/api/gen-profiles');
  state.form.gen_profile_id = String(saved.id);
  state.tuning = false;
  persistForm(state);
  await renderDraw();
  done(`参数已保存并应用：${saved.name} · ${saved.steps} 步 / CFG ${saved.cfg}`);
}

/** 把抽卡台表单当前值同步进 state，保留 filterMode / drawLens / bgTail 等扩展字段不丢失。 */
export function readDrawForm() {
  const get = (id) => $(id)?.value;
  if (get('#dPulls') === undefined) return;
  const prev = state.form || {};
  state.form = {
    ...prev,
    recipe_id: get('#dRecipe') ?? prev.recipe_id,
    pulls: num(get('#dPulls'), 3),
    count: num(get('#dCount'), 1),
    seed: get('#dSeed') ?? '',
    filter: get('#dFilter') ?? prev.filter,
    gen_profile_id: get('#dProfile') ?? prev.gen_profile_id,
  };
  const poolEl = $('#dFilterPool');
  if (poolEl) state.filterPool = poolEl.value;
  persistForm(state);
  updateFilterHint();
  const chips = $('#filterChips');
  if (chips) chips.innerHTML = filterChipsHtml(state.form.filter);
}

export function restoreForm() {
  restoreFormState(state);
  if (!['pool', 'concept', 'feel'].includes(state.form.filterMode)) {
    state.form.filterMode = 'pool';
  }
  if (!LENS_MODES.includes(state.form.drawLens)) {
    state.form.drawLens = 'inspire';
  }
  if (state.form.bgTail === undefined) state.form.bgTail = true;
  if (state.form.stage3dMode === undefined) state.form.stage3dMode = true;
}

export function questState(d) {
  const job = state.drawJobs[d.id];
  const imgs = state.drawImages[d.id] || [];
  // 重跑时优先展示实时排队/生成进度，避免旧图挡死进度反馈
  if (job) {
    const s = job.status;
    if (s === 'queued' || s === 'submitted') return { key: 'queued', text: imgs.length ? '重跑排队' : '排队中' };
    if (s === 'running' || s === 'cancelling') {
      const pct = Math.max(0, Math.min(99, Number(job.progress) || 0));
      return { key: 'running', text: `生成中 ${pct}%` };
    }
  }
  if (imgs.length) return { key: 'done', text: '已完成' };
  if (!job) return { key: 'todo', text: '待生成' };
  if (job.status === 'succeeded') return { key: 'running', text: '取图中' };
  return { key: job.status === 'cancelled' ? 'cancelled' : 'failed',
    text: job.status === 'cancelled' ? '已取消' : '失败' };
}

export function drawCard(d) {
  const chips = slotChips(d.detail);
  const st = questState(d);
  const no = String(d.idx ?? 1).padStart(2, '0');
  const rich = extractDrawRich(d.detail);
  const lockedN = (Array.isArray(d.detail) ? d.detail : [])
    .filter((x) => x && x.locked).length;
  const conflicts = Array.isArray(d.conflicts) ? d.conflicts : [];

  return `<article class="quest" data-card="${d.id}" data-status="${st.key}">
    <header class="quest-head">
      <span class="quest-badge">${esc(no)}</span>
      <div class="quest-title">
        <b>第 ${esc(d.idx ?? '?')} 抽${rich.artistMedia ? ` · ${esc(cut(rich.artistMedia.pickName, 18))}` : ''}</b>
        <span class="quest-sub">seed ${esc(d.seed ?? '随机')} · #${esc(d.id)}</span>
      </div>
      <span class="quest-flag" data-flag-for="${d.id}">${esc(st.text)}</span>
    </header>
    ${conflicts.map((cf) => `<div class="conflict-banner compact">
      <span>⚠ ${esc(cut(cf.message, 38))}</span>
      <button type="button" class="btn small" data-act="fix-gender" data-gender="${esc(cf.expected_gender)}">修为 ${cf.expected_gender === 'male' ? '1boy' : '1girl'}</button>
    </div>`).join('')}
    <div class="card-state" data-state-for="${d.id}">${drawStateHtml(d)}</div>
    ${rich.items.length ? `<div class="rich-slots">
      ${rich.items.slice(0, 6).map((it) => richSlotPillHtml(d.id, it, false)).join('')}
    </div>` : ''}
    <details class="card-prompt">
      <summary>prompt 快照与全槽位 · ${esc(cut(promptForDraw(d), 42))}</summary>
      <textarea data-prompt="${d.id}" id="prompt_${d.id}">${esc(promptForDraw(d))}</textarea>
      <div class="quest-loadout">
        <span class="quest-loadout-k">原始槽位明细${lockedN ? ` · ${lockedN} 项锁定` : ''}</span>
        <div class="tags">${chips || '<span class="hint">无槽位明细</span>'}</div>
        ${conceptStripHtml(d.detail, state.conceptThumbMap)}
      </div>
    </details>
    <footer class="quest-foot">
      <button class="btn small" data-act="copy" data-id="${d.id}">复制 prompt</button>
      <button class="btn small" data-act="adopt-draw" data-id="${d.id}" title="将本卡所有部位一键锁定到左侧装配面板">采纳此列</button>
      <button class="btn small" data-act="gen-one" data-id="${d.id}"
        data-force="1">${st.key === 'done' ? '再抽一版' : '生成此图'}</button>
    </footer>
  </article>`;
}

/** 一抽的状态区：已出图（支持五官 ROI 放大、五星打分、多图切换与重跑实时进度） + 未生图双锚点视觉预演。 */
export function drawStateHtml(d) {
  const job = state.drawJobs[d.id];
  const imgs = state.drawImages[d.id] || [];
  const roi = state.form.drawLens === 'inspire' && !!state.form.roiZoom;
  const activeRun = job && ['queued', 'submitted', 'running', 'cancelling'].includes(job.status);

  if (imgs.length) {
    const curIdx = Math.max(0, Math.min(imgs.length - 1, Number(state.cardImgIdx[d.id]) || 0));
    const im = imgs[curIdx];
    const pct = Math.max(0, Math.min(99, Number(job?.progress) || 0));
    return `<div class="shot">
      <div class="shot-frame${roi ? ' is-roi' : ''}">
        <img class="shot-img" src="/api/images/${im.id}/thumb" loading="lazy"
          alt="第 ${d.idx} 抽的生成图" data-act="img-open" data-id="${im.id}">
        ${roi ? '<span class="roi-badge">ROI 2.1x · 五官细节</span>' : ''}
      </div>
      ${activeRun ? `<div class="rerun-bar">
        <span class="hint">${job.status === 'running' ? `重跑中 ${pct}% (${job.step || 0}/${job.steps_total || 0})` : '重跑排队中…'}</span>
        <div class="bar"><i style="width:${job.status === 'running' ? pct : 12}%"></i></div>
      </div>` : ''}
      <div class="shot-ops">
        ${ratingStarsHtml(im.id, im.rating, { draw: d.id })}
        <button class="btn small" data-act="img-fav" data-id="${im.id}" data-draw="${d.id}"
          data-v="${im.favorite ? 0 : 1}">${im.favorite ? '★ 已收藏' : '☆ 收藏'}</button>
        <button class="btn small" data-act="gen-one" data-id="${d.id}" data-force="1">重跑</button>
        ${imgs.length > 1 ? `<button type="button" class="btn small" data-act="card-img-step" data-id="${d.id}"
          title="切换查看同一抽的历史生成版本">${curIdx + 1}/${imgs.length} ⇄</button>` : ''}
      </div>
    </div>`;
  }

  const rich = extractDrawRich(d.detail);
  const hideDupRole = state.form.drawLens === 'outfit' && !!state.form.compareRef;
  const rUrl = hideDupRole ? '' : (rich.roleMedia?.thumbUrl || '');
  const aUrl = rich.artistMedia?.thumbUrl || '';
  const previewHtml = (rUrl || aUrl) ? `<div class="pre-anchors${rUrl && aUrl ? ' dual' : ''}">
    ${rUrl ? `<div class="pre-cell${roi ? ' is-roi' : ''}"><img src="${esc(rUrl)}" alt="角色立绘预演" loading="lazy"><span>角色锚点</span></div>` : ''}
    ${aUrl ? `<div class="pre-cell${roi ? ' is-roi' : ''}"><img src="${esc(aUrl)}" alt="画师样图预演" loading="lazy"><span>画风锚点</span></div>` : ''}
  </div>` : '';

  if (!job) {
    return `${previewHtml}<div class="state-row"><span class="state">${rUrl || aUrl ? '视觉预演 · 待生图' : '待生成'}</span>
      <button class="btn small primary" data-act="gen-one" data-id="${d.id}">生成此图</button></div>`;
  }
  if (job.status === 'queued' || job.status === 'submitted') {
    return `${previewHtml}<div class="state-row"><span class="state running">排队中</span>
      <span class="hint">进度内联更新，无需跳页</span></div>`;
  }
  if (job.status === 'running' || job.status === 'cancelling') {
    const pct = Math.max(0, Math.min(99, Number(job.progress) || 0));
    return `${previewHtml}<div class="state-row"><span class="state running">生成中 ${pct}%</span>
      <span class="hint">${job.step || 0}/${job.steps_total || 0} 步</span></div>
      <div class="bar"><i style="width:${pct}%"></i></div>`;
  }
  if (job.status === 'succeeded') {
    return `${previewHtml}<div class="state-row"><span class="state succeeded">已完成</span>
      <span class="hint">正在取图…</span></div>`;
  }
  const cancelled = job.status === 'cancelled';
  return `${previewHtml}<div class="state-row"><span class="state ${cancelled ? 'cancelled' : 'failed'}">${cancelled ? '已取消' : '失败'}</span>
    <button class="btn small" data-act="gen-one" data-id="${d.id}" data-force="1">重试</button></div>
    ${job.error_message ? `<div class="err-text">${esc(cut(job.error_message, 200))}</div>` : ''}`;
}

export function updateDrawCard(id) {
  const did = Number(id);
  const d = state.draws.find((x) => x.id === did);
  if (!d) return;
  const drawIndex = state.draws.indexOf(d);
  // 胶片带同步更新已出图缩略图（即使当前焦点在别的套装上）
  if (drawIndex >= 0 && (state.drawImages[did] || []).length) {
    const filmBtn = document.querySelector(`.film-item[data-idx="${drawIndex}"]`);
    if (filmBtn) {
      const thumbUrl = `/api/images/${state.drawImages[did][0].id}/thumb`;
      const imgEl = filmBtn.querySelector('img');
      const ph = filmBtn.querySelector('.film-placeholder');
      if (imgEl) imgEl.src = thumbUrl;
      else if (ph) ph.outerHTML = `<img src="${esc(thumbUrl)}" alt="第 ${d.idx} 抽缩略" loading="lazy">`;
    }
  }
  const card = document.querySelector(`[data-card="${did}"]`);
  if (!card) return;
  const box = card.querySelector('[data-state-for]');
  if (box) box.innerHTML = drawStateHtml(d);
  const ta = card.querySelector(`#prompt_${did}`);
  if (ta && ta.dataset.edited !== '1') {
    const full = promptForDraw(d);
    if (ta.value !== full) ta.value = full;
    const summary = card.querySelector('.card-prompt summary');
    if (summary) summary.textContent = 'prompt 快照 · ' + cut(full, 42);
  }
  const st = questState(d);
  card.dataset.status = st.key;
  const flag = card.querySelector('[data-flag-for]');
  if (flag) flag.textContent = st.text;
  const footBtn = card.querySelector('.quest-foot [data-act="gen-one"]');
  if (footBtn && st.key === 'done') {
    footBtn.textContent = state.form.drawLens === 'outfit' ? '同词再出一版' : '再抽一版';
  }
}

export function paintStars(id, rating) {
  const cur = Math.max(0, Math.min(5, Number(rating) || 0));
  document.querySelectorAll(`[data-stars-for="${id}"]`).forEach((box) => {
    box.setAttribute('aria-label', `评分 ${cur} / 5`);
    box.querySelectorAll('.star').forEach((b, i) => {
      const n = i + 1;
      b.classList.toggle('on', n <= cur);
      b.dataset.v = n === cur ? 0 : n;
    });
  });
}

export async function refreshDrawStates(ids) {
  const list = (ids || []).map(Number).filter((x) => x > 0);
  if (!list.length) return;
  const rows = await api.get('/api/draws/status?draw_ids=' + list.join(','));
  for (const row of rows || []) {
    if (row.job) state.drawJobs[row.draw_id] = row.job;
    if (Array.isArray(row.images) && row.images.length) {
      state.drawImages[row.draw_id] = row.images;
    }
    if (row.gen_prompt) {
      state.drawPrompts[row.draw_id] = {
        prompt: row.gen_prompt, negative: row.gen_negative || '',
      };
    }
  }
  if (state.view === 'draw') list.forEach(updateDrawCard);
}

export async function renderDraw() {
  // 重绘前保护左栏滚动条与未保存的调参草稿，杜绝点选一次就跳顶丢草稿
  const prevSide = document.querySelector('.draw-side');
  const prevScroll = prevSide ? prevSide.scrollTop : 0;
  if (state.tuning && $('#tName')) {
    state.tuneDraft = { ...(state.tuneDraft || {}), ...tuningBody(state) };
  }
  const altEl = document.querySelector('details.asm-alternate');
  if (altEl) state.altOpen = !!altEl.open;
  saveAssembly();
  detachStage3DBeforeSwap();
  view.innerHTML = drawForm();
  if (state.form.stage3dMode !== false) {
    mountAndSyncStage3D(state, {
      onUserCameraChange: (cam, camTags, phase) => {
        const res = applyLiveCameraToWorkspace(cam, camTags, phase, { saveAssembly, asmSummaryText });
        if (res && res.extraCleaned) renderDraw();
        return res;
      },
    });
  }
  const nextSide = document.querySelector('.draw-side');
  if (nextSide && prevScroll > 0) nextSide.scrollTop = prevScroll;
  loadPortraits().catch(() => {});
}

export async function restoreLastDraw() {
  const raw = sessionStorage.getItem(LAST_SESSION_KEY);
  if (raw === '0') return;
  try {
    let sid = Number(raw || 0);
    if (!sid) {
      const recent = await api.get('/api/draws?limit=1');
      sid = Array.isArray(recent) && recent.length ? Number(recent[0].session_id) : 0;
    }
    if (!sid) return;
    const [s, rows] = await Promise.all([
      api.get(`/api/draw-sessions/${sid}`),
      api.get(`/api/draws?session_id=${sid}`),
    ]);
    if (Array.isArray(rows) && rows.length) {
      state.session = { session_id: sid, seed: s?.seed };
      state.draws = rows;
    } else {
      sessionStorage.setItem(LAST_SESSION_KEY, '0');
    }
  } catch (_) {
    sessionStorage.setItem(LAST_SESSION_KEY, '0');
  }
}

function pickedFacetsPayload() {
  const facets = state.facets || {};
  const picked = Object.fromEntries(Object.entries(facets).filter(([, v]) => v && v.length));
  return Object.keys(picked).length ? picked : undefined;
}

export async function doDraw({ generate = false } = {}) {
  readDrawForm();
  const drafted = commitAssemblyDrafts();
  const f = state.form;
  const useAssembly = !assemblyIsEmpty(state.assembly);
  const def = useAssembly
    ? assemblyToDefinition(state.assembly, { bgTail: f.bgTail !== false })
    : null;
  const body = {
    recipe_id: useAssembly ? null : num(f.recipe_id, null),
    definition: def,
    pulls: num(f.pulls, 3),
    count: 1,
    seed: num(f.seed, null),
    filter: useAssembly ? '' : String(f.filter || '').trim(),
    gen_profile_id: num(f.gen_profile_id, null),
  };
  const facets = pickedFacetsPayload();
  if (facets) body.facets = facets;
  const data = await api.post('/api/draw-sessions', body);
  state.session = data; state.draws = data.draws;
  state.warnings = data.warnings || [];
  state.selectedDrawIdx = 0; state.flippedCards = {}; state.cardImgIdx = {};
  state.drawJobs = {}; state.drawImages = {}; state.drawPrompts = {};
  sessionStorage.setItem(LAST_SESSION_KEY, String(data.session_id));
  await renderDraw();
  const note = drafted.rejected.length
    ? `；中文「${drafted.rejected.slice(0, 2).join('、')}」未加入（prompt 只收英文 tag）`
    : (drafted.added ? `；自由词已补入 ${drafted.added} 段` : '');
  if (generate && state.draws.length) {
    try {
      await submitJobs(state.draws.map((d) => d.id), { silent: true });
      done(`抽到 ${data.draws.length} 抽，已提交生图${note}`);
    } catch (err) {
      fail(err);
    }
  } else {
    done(`抽卡完成：${data.draws.length} 抽 / ${data.pool_count} 个池${note}`);
  }
}

/** 保持目标卡其余部位全部固定，仅单独重摇所点部位并追加新变体卡。 */
async function rerollSingleSlotFromCard(drawId, slotIdx) {
  const src = state.draws.find((x) => x.id === Number(drawId));
  if (!src) return;
  const rich = extractDrawRich(src.detail);
  const target = rich.items.find((x) => x.idx === Number(slotIdx));
  if (!target) return;
  const slots = rich.items.map((it) => {
    const grp = it.group || (it.scope === 'scene' ? '场景' : `P${(it.personIdx || 0) + 1}`);
    const poolSpec = it.kind || it.pool || it.slot;
    if (it.idx === target.idx) {
      return {
        pool: poolSpec,
        count: 1, weight: 1, group: grp, mode: 'random',
      };
    }
    const s = {
      pool: it.pool || poolSpec,
      count: 1, weight: 1, group: grp, mode: 'locked',
    };
    if (it.free) s.free = it.tags;
    else { s.pick = it.pickName; s.pick_tags = it.tags; }
    return s;
  });
  const countRow = (src.detail || []).find((x) => x && x.slot === 'count_tags');
  const countList = countRow ? splitTags(countRow.tags) : [];
  const countTags = countList.length ? countList.join(', ')
    : assemblyToDefinition(state.assembly).count_tags;
  const def = {
    fixed_head: 'masterpiece, best quality',
    count_tags: countTags,
    bg_tail: state.form.bgTail !== false,
    slots,
  };
  const body = {
    definition: def, pulls: 1, count: 1, seed: null,
    gen_profile_id: num(state.form.gen_profile_id, null),
  };
  const facets = pickedFacetsPayload();
  if (facets) body.facets = facets;
  const res = await api.post('/api/draw-sessions', body);
  if (Array.isArray(res.draws) && res.draws.length) {
    const fresh = { ...res.draws[0], idx: state.draws.length + 1 };
    state.draws.push(fresh);
    state.selectedDrawIdx = state.draws.length - 1;
    await renderDraw();
    done(`🎲 已单换「${target.shortLabel}」生成第 #${fresh.idx} 套变体`);
  }
}

/** 控制变量矩阵：保持当前人设与同一种子不变，自动挑 4 位不同画师并排对照。 */
async function runArtistMatrix() {
  readDrawForm();
  commitAssemblyDrafts();
  let poolArtists = (state.semantics.items || []).map((x) => x.name).filter(Boolean);
  if (poolArtists.length < 4) {
    try {
      const d = await api.get('/api/pools/items?kind=' + encodeURIComponent('画师') + '&limit=40');
      poolArtists = (d.items || []).map((x) => x.label).filter(Boolean);
    } catch (_) { /* 退回内置精选名 */ }
  }
  if (poolArtists.length < 4) {
    poolArtists = ['quasarcake', 'na tarapisu153', 'hxxg', 'takeshima eku'];
  }
  const shuffled = [...new Set(poolArtists)].sort(() => Math.random() - 0.5).slice(0, 4);
  const fixedSeed = num(state.form.seed, null) ?? Math.floor(100000 + Math.random() * 800000);
  const baseAsm = JSON.parse(JSON.stringify({
    people: state.assembly.people.length ? state.assembly.people : [makePerson(1)],
    scene: state.assembly.scene || makeScene(),
  }));
  // 若用户尚未打开任何人物部位，默认开启角色与衣着（先摇定一份共用底座，保证 4 张图严格同人同衣！）
  const baseCheck = assemblyToDefinition(baseAsm);
  const hasPersonContent = baseCheck.slots.some((s) => s.group !== '场景');
  if (!hasPersonContent && baseAsm.people[0]) {
    baseAsm.people[0].slots.role.mode = 'random';
    baseAsm.people[0].slots.outfit.mode = 'random';
    const seedRun = await api.post('/api/draw-sessions', {
      definition: assemblyToDefinition(baseAsm, { bgTail: state.form.bgTail !== false }),
      pulls: 1, count: 1, seed: fixedSeed,
      gen_profile_id: num(state.form.gen_profile_id, null),
    });
    const baseRich = extractDrawRich(seedRun.draws?.[0]?.detail || []);
    baseRich.items.forEach((it) => {
      if (it.scope === 'person' && it.asmKey && baseAsm.people[0].slots[it.asmKey]) {
        baseAsm.people[0].slots[it.asmKey] = {
          ...baseAsm.people[0].slots[it.asmKey],
          mode: 'locked', pick: it.pickName, tags: it.tags, free: '',
        };
      }
    });
  }
  const facets = pickedFacetsPayload();
  const results = await Promise.all(shuffled.map((artist) => {
    const clone = JSON.parse(JSON.stringify(baseAsm));
    clone.scene.artist = { kind: '画师', mode: 'locked', pick: artist, tags: artist, free: '', pool: '', pool_slug: '' };
    const req = {
      definition: assemblyToDefinition(clone, { bgTail: state.form.bgTail !== false }),
      pulls: 1, count: 1, seed: fixedSeed,
      gen_profile_id: num(state.form.gen_profile_id, null),
    };
    if (facets) req.facets = facets;
    return api.post('/api/draw-sessions', req);
  }));
  const merged = [];
  results.forEach((r, i) => {
    if (r?.draws?.[0]) merged.push({ ...r.draws[0], idx: i + 1 });
  });
  if (merged.length) {
    const lastSid = results[results.length - 1].session_id;
    state.session = { session_id: lastSid, seed: fixedSeed };
    sessionStorage.setItem(LAST_SESSION_KEY, String(lastSid));
    state.draws = merged;
    state.warnings = [];
    state.selectedDrawIdx = 0; state.flippedCards = {}; state.cardImgIdx = {};
    state.drawJobs = {}; state.drawImages = {}; state.drawPrompts = {};
    await renderDraw();
    done(`⊞ 已生成同 Seed (#${fixedSeed}) × 4 画师对照卡：${shuffled.join(' / ')}`);
  }
}

/** 提交生图。不再强制跳任务队列：状态与图回到结果卡片上，页面不离开。 */
export async function submitJobs(ids, opts = {}) {
  const list = (ids || []).map(Number).filter((x) => x > 0);
  if (!list.length) return null;
  const profileId = num(state.form.gen_profile_id, null);
  const data = await api.post('/api/jobs', {
    draw_ids: list, gen_profile_id: profileId, force: !!opts.force,
  });
  list.forEach((did) => {
    state.drawJobs[did] = { ...(state.drawJobs[did] || {}),
      draw_id: did, status: 'queued', progress: 0 };
  });
  if (state.view === 'draw') list.forEach(updateDrawCard);
  if (!opts.silent) {
    done(`已提交 ${data.created.length} 个任务` +
      `${data.reused.length ? `，复用 ${data.reused.length} 个` : ''}`);
  }
  if (opts.gotoJobs) location.hash = '#jobs';
  return data;
}

// ---- 动作注册表：data-act → 处理器（app.js 事件委派调用）----
export const actions = {
  'draw-and-gen': async () => {
    await doDraw({ generate: true });
  },
  'draw': async () => {
    await doDraw();
  },
  'tune-open': async () => {
    await openTuning();
  },
  'tune-save': async () => {
    await saveTuning();
  },
  'draw-clear': async () => {
    state.draws = []; state.session = null; state.warnings = [];
    sessionStorage.setItem(LAST_SESSION_KEY, '0');
    await refresh('draw');
  },
  'gen-all': async () => {
    await submitJobs(state.draws.map((d) => d.id));
  },
  'gen-one': async (btn) => {
    const id = Number(btn.dataset.id);
    await submitJobs([id], { force: btn.dataset.force === '1' });
  },
  'copy': async (btn) => {
    const id = Number(btn.dataset.id);
    const el = $(`#prompt_${id}`);
    if (el) {
      await navigator.clipboard.writeText(el.value);
      done('已复制 prompt');
    }
  },
  'draw-lens': async (btn) => {
    const v = btn.dataset.v;
    if (!LENS_MODES.includes(v)) return;
    state.form.drawLens = v;
    persistForm(state);
    await renderDraw();
  },
  'toggle-bgtail': async () => {
    state.form.bgTail = !(state.form.bgTail !== false);
    persistForm(state);
    await renderDraw();
    done(state.form.bgTail ? '已开启背景置尾防串色（下次抽卡生效）' : '已切回默认场景前置词序');
  },
  'toggle-roi': async () => {
    state.form.roiZoom = !state.form.roiZoom;
    persistForm(state);
    await renderDraw();
  },
  'toggle-ref': async () => {
    state.form.compareRef = !state.form.compareRef;
    persistForm(state);
    await renderDraw();
  },
  'matrix-artists': async () => {
    await runArtistMatrix();
  },
  'adopt-draw': async (btn) => {
    const d = state.draws.find((x) => x.id === Number(btn.dataset.id));
    if (!d) return;
    const n = adoptDrawToAssembly(extractDrawRich(d.detail).items);
    await renderDraw();
    done(`✓ 已将第 #${d.idx} 抽的 ${n} 个部位锁入左侧装配面板`);
  },
  'slot-lock': async (btn) => {
    const d = state.draws.find((x) => x.id === Number(btn.dataset.draw));
    if (!d) return;
    const it = extractDrawRich(d.detail).items.find((x) => x.idx === Number(btn.dataset.idx));
    if (!it) return;
    const res = applySlotLockToAssembly({
      scope: it.scope, key: it.asmKey, personIdx: it.personIdx,
      pickName: it.pickName, tags: it.tags, free: it.free,
    });
    await renderDraw();
    if (res.ok) {
      done(res.locked ? `🔒 已锁定「${it.shortLabel}：${cut(it.primary, 20)}」` : `已解除「${it.shortLabel}」锁定`);
    }
  },
  'slot-reroll': async (btn) => {
    await rerollSingleSlotFromCard(btn.dataset.draw, btn.dataset.idx);
  },
  'card-flip': async (btn) => {
    const id = Number(btn.dataset.id);
    const next = !state.flippedCards[id];
    state.flippedCards[id] = next;
    const card = document.querySelector(`.tcg-quest[data-card="${id}"]`);
    if (card) card.classList.toggle('is-flipped', next);
    else await renderDraw();
  },
  'select-draw': async (btn) => {
    state.selectedDrawIdx = Number(btn.dataset.idx) || 0;
    await renderDraw();
  },
  'fix-gender': async (btn) => {
    const g = btn.dataset.gender === 'male' ? 'male' : 'female';
    if (!state.assembly.people.length) state.assembly.people.push(makePerson(state.assembly.nextUid++, g));
    else state.assembly.people[0].gender = g;
    state.assembly.tab = 'people';
    saveAssembly();
    await renderDraw();
    done(`已将 P1 性别修正为「${g === 'male' ? '男 (1boy)' : '女 (1girl)'}」，点抽卡即可按新人数重出`);
  },
  'card-img-step': async (btn) => {
    const did = Number(btn.dataset.id);
    const list = state.drawImages[did] || [];
    if (list.length <= 1) return;
    state.cardImgIdx[did] = ((Number(state.cardImgIdx[did]) || 0) + 1) % list.length;
    updateDrawCard(did);
  },
  'style-feel-go': async (btn) => {
    const preset = btn.dataset.v || '';
    const q = preset || ($('#styleFeelQ')?.value.trim() || '');
    state.semantics.q = q;
    const d = await api.get('/api/semantics/suggest?' + new URLSearchParams({ q, top_k: '10' }).toString());
    state.semantics.items = d.items || [];
    state.semantics.ready = true;
    await renderDraw();
  },
  'style-pick-artist': async (btn) => {
    const name = String(btn.dataset.v || '').trim();
    if (!name) return;
    const res = applySlotLockToAssembly({ scope: 'scene', key: 'artist', pickName: name, tags: name, free: false });
    await renderDraw();
    done(res.locked ? `🎨 已将画师「${name}」锁入场景画师格` : `已解除画师「${name}」锁定`);
  },
};
