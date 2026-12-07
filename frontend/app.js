// 抽卡工作台前端：原生 ES Modules，零构建链。
import { api, jobStream, friendlyError } from './api.js';
import { esc } from './detail.js';
import { state } from './store.js';
import { restoreFacets } from './state.js';
import { restoreAssembly, asmSearchNow, asmQueryInput, asmPoolQInput, asmPoolChange, actions as assemblyActions } from './features/assembly.js';
import { vocabInput, vocabKeydown, vocabBlur, actions as vocabActions } from './features/vocab.js';
import { onQuickFilterInput, onQuickFilterKey } from './features/quickfilter.js';
import { suggestInput, suggestKey, suggestBlur, initSuggest } from './features/suggest.js';
import { renderPools, actions as poolActions } from './views/pools.js';
import { renderRecipes, actions as recipeActions } from './views/recipes.js';
import { renderJobs, refreshJobsBody, setStreamState, actions as jobActions } from './views/jobs.js';
import { renderGallery, refreshGallery, actions as galleryActions } from './views/gallery.js';
import { renderSettings, actions as settingsActions } from './views/settings.js';
import {
  renderDraw, updateDrawCard, refreshDrawStates, paintStars,
  readDrawForm, restoreForm, restoreLastDraw, switchTuneWorkflow,
  actions as drawActions,
} from './views/draw.js';
import { renderConceptPage, actions as conceptActions } from './views/concepts.js';
import { onCoverOver, onCoverOut, onThumbOver, onThumbOut, hideThumbPop } from './features/covers.js';
import { $, view, fail, done } from './core/ui.js';
import { updateStatus, onRoute, registerView } from './core/router.js';
import { conceptDetailHtml } from './widgets.js';
import { previewDrawOnStage3D } from './stage3d/stage_runtime.js';

async function refreshBase() {
  const [recipes, profiles, pools, batches, config, comfy, jobs] = await Promise.all([
    api.get('/api/recipes'), api.get('/api/gen-profiles'), api.get('/api/pools'),
    api.get('/api/pools/batches'), api.get('/api/config'),
    api.get('/api/comfy/status'), api.get('/api/jobs'),
  ]);
  Object.assign(state, { recipes, profiles, pools, batches, config, comfy, jobs });
  updateStatus();
}

function onKeydown(e) {
  const t = e.target;
  const tag = (t && t.tagName) ? t.tagName.toLowerCase() : '';
  if (state.view === 'draw' && state.form.drawLens === 'outfit'
      && !['input', 'textarea', 'select'].includes(tag) && state.draws.length > 1) {
    if (e.key === 'ArrowRight') {
      e.preventDefault();
      state.selectedDrawIdx = (state.selectedDrawIdx + 1) % state.draws.length;
      renderDraw();
      return;
    }
    if (e.key === 'ArrowLeft') {
      e.preventDefault();
      state.selectedDrawIdx = (state.selectedDrawIdx - 1 + state.draws.length) % state.draws.length;
      renderDraw();
      return;
    }
  }
  if (t.id === 'styleFeelQ' && e.key === 'Enter') {
    const go = document.querySelector('[data-act="style-feel-go"]');
    if (go) go.click();
    return;
  }
  if (!t || !t.dataset) return;
  if (t.dataset.qf) { onQuickFilterKey(t, e); return; }
  if (t.dataset.suggest && suggestKey(t, e)) return;
  if (t.dataset.act === 'asm-q' && e.key === 'Enter') asmSearchNow(t);
  if (t.dataset.act === 'asm-extra') vocabKeydown(t, e);
}

// ---- 动作注册表（跨域动作留在 app.js：路由重试、图片评分要同时更新三个视图）----
const coreActions = {
  'view-retry': async () => { await onRoute(); },
  'img-rate': async (btn) => { await rateImage(btn, { rating: Number(btn.dataset.v) }); },
  'img-fav': async (btn) => { await rateImage(btn, { favorite: btn.dataset.v === '1' }); },
};

async function rateImage(btn, body) {
  const id = Number(btn.dataset.id);
  const rating = body.rating ?? null;
  const fav = body.favorite ?? null;
  await api.patch('/api/images/' + id, body);
  state.covers.cache = {};

  if (state.view === 'concept') {
    const item = state.conceptPage.items.find((x) => x.id === id);
    if (item) {
      if (rating !== null) item.rating = rating;
      if (fav !== null) item.favorite = fav;
    }
    view.innerHTML = conceptDetailHtml(state.conceptPage);
  } else {
    const lists = state.view === 'gallery'
      ? [state.images] : Object.values(state.drawImages);
    for (const list of lists) {
      const im = list.find((x) => x.id === id);
      if (!im) continue;
      if (rating !== null) im.rating = rating;
      if (fav !== null) im.favorite = fav;
    }
    if (state.view === 'gallery') {
      refreshGallery();
    } else {
      if (rating !== null) paintStars(id, rating);
      if (fav !== null) {
        document.querySelectorAll(`[data-act="img-fav"][data-id="${id}"]`).forEach((b) => {
          b.dataset.v = fav ? 0 : 1;
          b.textContent = fav ? '★ 已收藏' : '☆ 收藏';
        });
      }
    }
    const did = Number(btn.dataset.draw);
    if (state.view === 'draw' && did) updateDrawCard(did);
  }
  done(rating !== null ? '评分已保存' : '收藏已更新');
}

const handlers = {
  ...coreActions,
  ...drawActions,
  ...assemblyActions,
  ...vocabActions,
  ...conceptActions,
  ...poolActions,
  ...recipeActions,
  ...jobActions,
  ...galleryActions,
  ...settingsActions,
};

async function onClick(e) {
  const btn = e.target.closest('[data-act]');
  if (!btn) return;
  try {
    const handler = handlers[btn.dataset.act];
    if (handler) await handler(btn);
  } catch (err) { fail(err); }
}

function onInput(e) {
  const t = e.target;
  if (t.dataset && t.dataset.qf) { onQuickFilterInput(t); return; }
  if (t.dataset && t.dataset.suggest) suggestInput(t);
  if (t.dataset && t.dataset.asmPoolQ !== undefined) { asmPoolQInput(t); return; }
  if (t.dataset && t.dataset.act === 'asm-q') { asmQueryInput(t); return; }
  if (t.dataset && t.dataset.act === 'asm-extra') { vocabInput(t); return; }
  if (['dPulls', 'dCount', 'dSeed', 'dProfile'].includes(t.id)) {
    readDrawForm();
  }
  if (t.id?.startsWith('prompt_')) {
    const d = state.draws.find((x) => x.id === Number(t.id.slice(7)));
    if (d) d.prompt = t.value;
    t.dataset.edited = '1';
  }
}

function onChange(e) {
  const t = e.target;
  if (t.dataset && t.dataset.suggest) suggestBlur();
  if (t.dataset && t.dataset.act === 'asm-extra') { vocabBlur(); return; }
  if (t.dataset && t.dataset.act === 'asm-pool') { asmPoolChange(t); return; }
  if (t.id === 'tWorkflow') { switchTuneWorkflow(t.value); }
}

function startStream() {
  jobStream((ev) => {
    if (!ev || !ev.job_id) return;
    const normEv = ('error' in ev && !('error_message' in ev))
      ? { ...ev, error_message: ev.error || '' }
      : ev;
    const j = state.jobs.find((x) => x.id === normEv.job_id);
    if (j) Object.assign(j, normEv);
    else state.jobs.unshift({ id: normEv.job_id, draw_id: normEv.draw_id ?? '-', created_at: '', ...normEv });

    const did = Number(normEv.draw_id ?? j?.draw_id);
    if (did > 0) {
      state.drawJobs[did] = { ...(state.drawJobs[did] || {}), ...normEv };
      if (ev.status === 'succeeded') {
        state.covers.cache = {};
        const ids = Array.isArray(ev.image_ids) ? ev.image_ids : [];
        if (ids.length) state.drawImages[did] = ids.map((id) => ({ id, rating: 0, favorite: false }));
        if (state.view === 'draw') {
          updateDrawCard(did);
          refreshDrawStates([did]).then(() => updateDrawCard(did)).catch(() => {});
        }
      } else if (state.view === 'draw') {
        updateDrawCard(did);
      }
    }

    if (state.view === 'jobs') refreshJobsBody();
    if (ev.status === 'succeeded' && state.view === 'gallery') {
      renderGallery().catch(fail);
    }
  }, (ok) => {
    setStreamState(ok);
    if (state.view !== 'jobs') {
      const el = $('#streamState');
      if (el) el.textContent = ok ? 'SSE 实时连接' : 'SSE 断开，重连中…';
    }
  });
}

function onCardStagePreviewOver(e) {
  if (state.view !== 'draw') return;
  const card = e.target && e.target.closest ? e.target.closest('.draw-main [data-card]') : null;
  if (!card) return;
  if (e.relatedTarget && card.contains(e.relatedTarget)) return;
  const did = Number(card.dataset.card);
  const d = state.draws.find((x) => x.id === did);
  if (d) previewDrawOnStage3D(d, state);
}

function onCardStagePreviewOut(e) {
  if (state.view !== 'draw') return;
  const fromCard = e.target && e.target.closest ? e.target.closest('.draw-main [data-card]') : null;
  if (!fromCard) return;
  const rel = e.relatedTarget;
  if (rel && fromCard.contains(rel)) return;
  previewDrawOnStage3D(null, state);
}

async function boot() {
  view.addEventListener('click', onClick);
  view.addEventListener('change', onChange);
  view.addEventListener('input', onInput);
  view.addEventListener('keydown', onKeydown);
  window.addEventListener('keydown', (e) => {
    if (!view.contains(e.target)) onKeydown(e);
  });
  view.addEventListener('mouseover', onCoverOver);
  view.addEventListener('mouseout', onCoverOut);
  view.addEventListener('focusin', onCoverOver);
  view.addEventListener('focusout', onCoverOut);
  view.addEventListener('mouseover', onThumbOver);
  view.addEventListener('mouseout', onThumbOut);
  view.addEventListener('focusin', onThumbOver);
  view.addEventListener('focusout', onThumbOut);
  view.addEventListener('mouseover', onCardStagePreviewOver);
  view.addEventListener('mouseout', onCardStagePreviewOut);
  window.addEventListener('scroll', hideThumbPop, true);
  window.addEventListener('scroll', () => previewDrawOnStage3D(null, state), true);
  initSuggest();
  document.querySelectorAll('#nav button').forEach((b) =>
    b.addEventListener('click', () => { location.hash = '#' + b.dataset.view; }));
  window.addEventListener('hashchange', onRoute);
  $('#lightboxClose').addEventListener('click', () => { $('#lightbox').hidden = true; });
  $('#lightbox').addEventListener('click', (e) => {
    if (e.target.id === 'lightbox') $('#lightbox').hidden = true;
  });
  try {
    restoreForm();
    restoreAssembly();
    restoreFacets(state);
    await refreshBase();
    await restoreLastDraw();
    if (state.draws.length) {
      await refreshDrawStates(state.draws.map((d) => d.id)).catch(() => {});
    }
    startStream();
    await onRoute();
  } catch (err) {
    view.innerHTML = `<div class="panel err-text">初始化失败：${esc(friendlyError(err))}<br>
      请确认 start.bat 正在运行，并刷新页面重试。</div>`;
  }
}

registerView('draw', renderDraw);
registerView('concept', renderConceptPage);
registerView('pools', renderPools);
registerView('recipes', renderRecipes);
registerView('jobs', renderJobs);
registerView('gallery', renderGallery);
registerView('settings', renderSettings);

boot();
