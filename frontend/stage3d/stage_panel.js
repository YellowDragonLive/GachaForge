// 3D 空间摄影棚面板 HTML 组装器与「空间 ↔ 词汇」实时双向绑定桥。
//
// 布局遵循已拍板的工业标注规范：
//   1. 顶栏环境三件套天幕（画风 · 画师 · 背景[置尾]）—— 消灭「场景/人物」互斥切换 Tab
//   2. 左停靠轨（角色 · 发型 · 衣着） + 中央净空 3D 视口 + 右停靠轨（表情 · 装备 · 动作）
//   3. 覆盖层动态 45° 折线引线实时牵引 3D 骨骼点，任何旋转角度文字零重叠、零挡主体
//   4. 底栏双向相机机位舱：转 3D 实时改写构图词汇；选词/锁回实时驱动相机与骨骼飞控

import { cut, esc } from '../detail.js';
import { state } from '../store.js';
import { DOLL_PARTS, personTitle, portraitKeys } from '../widgets.js';
import {
  DEFAULT_CAMERA,
  compileWorkspaceToStageSpec,
  rewriteTagsWithCamera,
  stripManagedCameraTags,
} from './lexicon_space.js';

function slotValSummary(cfg) {
  const c = cfg || { mode: 'off', pick: '', kind: '' };
  const mode = (c.mode === 'locked' || c.mode === 'random') ? c.mode : 'off';
  const hand = mode === 'locked' && !c.pick && !!c.free;
  if (mode === 'locked') {
    return { mode, hand, main: c.pick || c.free || '已锁定', sub: c.tags || c.free || '' };
  }
  if (mode === 'random') {
    const pool = String(c.pool || '') || `${c.kind || '全部'}池`;
    return { mode, hand: false, main: '🎲 随机抽取', sub: pool };
  }
  return { mode: 'off', hand: false, main: '未启用', sub: '' };
}

function canopySlotHtml(key, label, icon, cfg, isPicking, badge = '') {
  const info = slotValSummary(cfg);
  return `<button type="button"
    class="s3d-canopy-card m-${info.mode}${isPicking ? ' is-open' : ''}${info.hand ? ' is-free' : ''}"
    data-act="asm-open" data-scope="scene" data-key="${key}"
    title="${esc(`${label}：${info.main}${info.sub ? ' · ' + info.sub : ''}`)}">
    <span class="s3d-card-head">
      <i class="stat-dot"></i>
      <span class="s3d-card-k">${icon} ${esc(label)}</span>
      ${badge ? `<em class="s3d-mini-tag">${esc(badge)}</em>` : ''}
    </span>
    <span class="s3d-card-v">${esc(cut(info.main, 22))}</span>
  </button>`;
}

function railSlotHtml(person, key, label, side, isPicking) {
  const cfg = person?.slots?.[key] || { mode: 'off', pick: '', kind: '' };
  const info = slotValSummary(cfg);
  return `<button type="button"
    class="s3d-rail-card m-${info.mode}${isPicking ? ' is-open' : ''}${info.hand ? ' is-free' : ''}"
    data-act="asm-open" data-scope="person" data-uid="${person.uid}" data-key="${key}"
    data-rail-key="${key}" data-rail-side="${side}" data-slot-mode="${info.mode}"
    title="${esc(`${label}：${info.main}${info.sub ? ' · ' + info.sub : ''}`)}">
    <span class="s3d-card-head">
      <i class="stat-dot"></i>
      <span class="s3d-card-k">${esc(label)}</span>
    </span>
    <span class="s3d-card-v">${esc(cut(info.main, 24))}</span>
    ${info.mode === 'random' && info.sub ? `<span class="s3d-card-sub">${esc(cut(info.sub, 14))}</span>` : ''}
  </button>`;
}

export function cameraHudChipsHtml(spec, compCfg, focusUid = 0) {
  const camLocked = compCfg && compCfg.mode === 'locked';
  const chips = (spec.camTags?.chips || []).map((c) =>
    `<span class="s3d-cam-chip" title="${esc(c.en)}">${esc(c.zh)} <code>${esc(c.en)}</code></span>`,
  ).join('');
  const focusActor = (spec.actors || []).find((ac) => ac.uid === Number(focusUid)) || spec.actors?.[0];
  const poseTag = focusActor?.pose
    ? `<span class="s3d-pose-pill" title="L2 词汇逆向驱动骨骼姿态">🧍 ${esc(focusActor.pose.label)}</span>`
    : '';
  const lightTag = spec.lightMood && spec.lightMood.key !== 'pure_isolated'
    ? `<span class="s3d-pose-pill is-light" title="L2 背景/光影词驱动四灯色温">💡 ${esc(spec.lightMood.label)}</span>`
    : '';
  const syncNote = camLocked
    ? ''
    : '<span class="s3d-cam-unpinned">构图未锁 · 拖动 3D 视角即实时写入词汇</span>';
  return `${chips}${poseTag}${lightTag}${syncNote}`;
}

function conflictsListHtml(conflicts) {
  return (conflicts || []).map((cf) => `<div class="s3d-conflict-item">
    <b>⚠ ${esc(cf.title)}</b><span>${esc(cf.message)}</span>
  </div>`).join('');
}
export function buildStage3dPanelHtml(deps = {}) {
  const { asmPickerHtml, asmGroupInputHtml } = deps;
  const a = state.assembly;
  const f = state.form || {};
  const people = a.people || [];
  const scene = a.scene || {};

  // 确定当前焦点人物（默认 P1）
  let focusIdx = people.findIndex((p) => p.uid === Number(a.stageFocusUid || 0));
  if (focusIdx < 0) focusIdx = 0;
  const focusPerson = people[focusIdx] || null;
  if (focusPerson) a.stageFocusUid = focusPerson.uid;

  const profile = (state.profiles || []).find((p) => String(p.id) === String(f.gen_profile_id || ''));
  const spec = compileWorkspaceToStageSpec(a, {
    profilePositive: profile?.positive || '',
    facets: state.facets || {},
    bgTail: f.bgTail !== false,
    fallbackCamera: a.stageCam || DEFAULT_CAMERA,
  });

  const isSceneOpen = (k) => a.picking && a.picking.scope === 'scene' && a.picking.key === k;
  const isPersonOpen = (k) => focusPerson && a.picking && a.picking.scope === 'person'
    && a.picking.uid === focusPerson.uid && a.picking.key === k;

  const pTabs = people.map((p, idx) => {
    const active = focusPerson && p.uid === focusPerson.uid;
    const pName = personTitle(p) || '随机';
    const gShort = p.gender === 'male' ? '男' : (p.gender === 'other' ? '他' : '女');
    return `<button type="button" class="s3d-ptab${active ? ' on' : ''}"
      data-act="s3d-focus-p" data-uid="${p.uid}"
      title="${esc(`切换至 P${idx + 1} (${gShort}) · ${pName}`)}">
      <b>P${idx + 1}</b><span>${esc(cut(pName, 8))}</span>
    </button>`;
  }).join('');

  const g = focusPerson?.gender || 'female';
  const gBtn = (v, t) => focusPerson
    ? `<button type="button" class="${g === v ? 'on' : ''}" data-act="asm-gender" data-uid="${focusPerson.uid}" data-v="${v}">${t}</button>`
    : '';
  const roleKeys = focusPerson ? portraitKeys(focusPerson.slots?.role || {}) : [];
  const roleName = focusPerson ? personTitle(focusPerson) : '';

  const conflictsHtml = `<div class="s3d-conflicts" id="s3dConflictsBox"${spec.conflicts.length ? '' : ' hidden'}>
    ${conflictsListHtml(spec.conflicts)}
  </div>`;

  const partLabel = (k) => (DOLL_PARTS.find((d) => d.key === k) || {}).label || k;

  const workbenchHtml = focusPerson
    ? `<div class="s3d-workbench">
        <div class="s3d-rail is-left">
          ${railSlotHtml(focusPerson, 'role', '角色', 'l', isPersonOpen('role'))}
          ${railSlotHtml(focusPerson, 'hair', partLabel('hair'), 'l', isPersonOpen('hair'))}
          ${railSlotHtml(focusPerson, 'outfit', partLabel('outfit'), 'l', isPersonOpen('outfit'))}
        </div>
        <div class="s3d-center-col">
          <div class="s3d-viewport-host" title="左键拖拽 360° 环绕俯仰 · 滚轮推拉景别 · Shift+拖拽荷兰角倾斜 · 双击复位"></div>
        </div>
        <div class="s3d-rail is-right">
          ${railSlotHtml(focusPerson, 'face', partLabel('face'), 'r', isPersonOpen('face'))}
          ${railSlotHtml(focusPerson, 'gear', partLabel('gear'), 'r', isPersonOpen('gear'))}
          ${railSlotHtml(focusPerson, 'action', partLabel('action'), 'r', isPersonOpen('action'))}
        </div>
        <svg class="s3d-leaders-svg" aria-hidden="true"></svg>
      </div>`
    : `<div class="s3d-workbench is-empty-cast">
        <div class="s3d-center-col">
          <div class="s3d-viewport-host" title="当前为 0 人纯远景模式（no humans），可拖动调整场景镜头角度"></div>
        </div>
        <div class="s3d-empty-overlay">
          <span>当前 0 人 · 纯场景出图（自动写 <code>no humans</code>）</span>
          <button type="button" class="btn small primary" data-act="asm-add">＋ 添加人物上台</button>
        </div>
      </div>`;

  const compCfg = scene.composition || { mode: 'off', pick: '', tags: '' };
  const compInfo = slotValSummary(compCfg);

  return `<div class="s3d-panel">
    <div class="s3d-toolbar">
      <div class="s3d-cast-bar">
        ${pTabs}
        <button type="button" class="s3d-icon-btn" data-act="asm-add" title="添加新人物上台（自动防碰撞错位站位）">＋人</button>
        ${focusPerson ? `
          <span class="asm-gender s3d-gender">${gBtn('female', '女')}${gBtn('male', '男')}${gBtn('other', '他')}</span>
          ${roleKeys.length ? `<button type="button" class="asm-hist-link" data-act="asm-portrait" data-uid="${focusPerson.uid}"
            data-portrait="${esc(roleKeys.join(','))}" data-title="${esc(roleName)}" title="查看该角色历史出图">图鉴</button>` : ''}
          <button type="button" class="s3d-icon-btn" data-act="asm-copy" data-uid="${focusPerson.uid}" title="复制当前人物配置">复制</button>
          <button type="button" class="s3d-icon-btn danger" data-act="asm-del" data-uid="${focusPerson.uid}" title="移除当前人物（全删即为纯场景）">移除</button>
        ` : ''}
      </div>
      <div class="s3d-view-ops">
        <button type="button" class="s3d-icon-btn${f.stage3dWide ? ' on' : ''}" data-act="s3d-wide"
          title="展开/收起宽屏摄影棚视口">${f.stage3dWide ? '窄栏' : '宽屏'}</button>
        <button type="button" class="s3d-icon-btn" data-act="s3d-toggle"
          title="切换为经典 2D 表格纸娃娃视图">2D 表</button>
      </div>
    </div>

    ${conflictsHtml}

    <!-- 顶栏环境三件套天幕（与人物同屏常驻，告别场景/人物互斥页签） -->
    <div class="s3d-canopy">
      ${canopySlotHtml('style', '画风', '🎨', scene.style, isSceneOpen('style'))}
      ${canopySlotHtml('artist', '画师', '✒️', scene.artist, isSceneOpen('artist'))}
      ${canopySlotHtml('background', '背景', '🏞️', scene.background, isSceneOpen('background'), f.bgTail !== false ? '置尾' : '')}
    </div>

    <!-- 中央净空 3D 骨骼舞台 + 左右双轨停靠 + 动态 45° 折线引线 -->
    ${workbenchHtml}

    <!-- 底栏双向机位构图舱：拖动 3D 实时改构图词 / 点选构图词实时飞镜头 -->
    <div class="s3d-cam-bar">
      <div class="s3d-cam-top">
        <button type="button" class="s3d-comp-trigger m-${compInfo.mode}${isSceneOpen('composition') ? ' is-open' : ''}"
          data-act="asm-open" data-scope="scene" data-key="composition"
          title="${esc(`点击打开构图卡池或切换随机/关闭；当前：${compInfo.main}`)}">
          <i class="stat-dot"></i>
          <span>🎥 构图</span>
          <b class="s3d-comp-val">${esc(cut(compInfo.main, 22))}</b>
        </button>
        <button type="button" class="s3d-icon-btn" id="s3dCamUnlockBtn" data-act="s3d-cam" data-preset="unlock"
          ${compInfo.mode === 'locked' ? '' : 'hidden'}
          title="解除构图机位锁定（恢复关闭）">解锁</button>
      </div>
      <div class="s3d-cam-chips" id="s3dCamChips">${cameraHudChipsHtml(spec, compCfg, focusPerson?.uid)}</div>
      <div class="s3d-cam-presets">
        <button type="button" data-act="s3d-cam" data-preset="front" title="正视平拍 (front view)">正视</button>
        <button type="button" data-act="s3d-cam" data-preset="q34" title="黄金 3/4 侧立绘角 (three-quarter view)">3/4侧</button>
        <button type="button" data-act="s3d-cam" data-preset="back" title="背影越肩回眸 (from behind, looking back)">回眸</button>
        <button type="button" data-act="s3d-cam" data-preset="above" title="高机位俯拍 (from above, high angle)">俯拍</button>
        <button type="button" data-act="s3d-cam" data-preset="below" title="低机位仰拍 (from below, low angle)">仰拍</button>
        <button type="button" data-act="s3d-cam" data-preset="closeup" title="推近至特写/上半身">特写</button>
        <button type="button" data-act="s3d-cam" data-preset="full" title="拉远至全身入画 (full body)">全身</button>
        <button type="button" data-act="s3d-cam" data-preset="fov" title="切换广角透视 / 标准 / 长焦压缩">焦段</button>
        <button type="button" data-act="s3d-cam" data-preset="dutch" title="切换荷兰角倾斜镜头 (dutch angle)">倾斜</button>
        <button type="button" data-act="s3d-cam" data-preset="reset" title="复位标准机位">↺</button>
      </div>
    </div>

    ${a.picking ? asmPickerHtml(a.picking.key) : ''}

    <div class="s3d-extra-inputs">
      ${focusPerson ? asmGroupInputHtml('person', focusPerson.uid, `P${focusIdx + 1} 意群`) : ''}
      ${asmGroupInputHtml('scene', 0, '场景意群')}
    </div>
  </div>`;
}

/**
 * 当用户在 3D 视口亲手拖拽旋转/滚轮推拉/点击导演机位钮时触发：
 * 原位重写构图槽词汇（保留非相机特效词），清扫自由词中的反向旧视角词，并零闪烁更新局部 HUD。
 */
export function applyLiveCameraToWorkspace(cam, camTags, phase, deps = {}) {
  const { saveAssembly, asmSummaryText } = deps;
  const a = state.assembly;
  const comp = a.scene.composition || (a.scene.composition = { kind: '构图', mode: 'off', pick: '', tags: '', free: '' });
  const prevRaw = comp.mode === 'locked' ? (comp.free || comp.tags || comp.pick || '') : '';
  const merged = rewriteTagsWithCamera(prevRaw, camTags);

  comp.mode = 'locked';
  comp.free = merged;
  comp.pick = '';
  comp.tags = merged;
  a.stageCam = { ...cam, _tagSig: merged };

  // 清扫意群自由词中可能残留的旧冲突视角词（如刚从别处锁进 extra 的 from below / full body）
  let extraCleaned = false;
  if (phase === 'commit') {
    const absYaw = Math.abs(cam.yawDeg || 0);
    for (const grp of [a.scene, ...(a.people || [])]) {
      if (!grp || !grp.extra) continue;
      const before = String(grp.extra).trim();
      const after = stripManagedCameraTags(before, { dropLookingBack: absYaw <= 105 }).join(', ');
      if (after !== before) {
        grp.extra = after;
        extraCleaned = true;
      }
    }
    saveAssembly();
  }

  // 零重绘局部刷新构图槽文案、解锁钮、冲突横幅、机位芯片与顶栏摘要
  const profile = (state.profiles || []).find((p) => String(p.id) === String(state.form?.gen_profile_id || ''));
  const liveSpec = compileWorkspaceToStageSpec(a, {
    profilePositive: profile?.positive || '',
    facets: state.facets || {},
    bgTail: state.form?.bgTail !== false,
    fallbackCamera: cam,
  });

  if (typeof document !== 'undefined') {
    const compBtn = document.querySelector('.s3d-comp-trigger');
    if (compBtn) {
      compBtn.classList.remove('m-off', 'm-random');
      compBtn.classList.add('m-locked');
      const valEl = compBtn.querySelector('.s3d-comp-val');
      if (valEl) valEl.textContent = cut(merged, 22);
    }
    const unlockBtn = document.getElementById('s3dCamUnlockBtn');
    if (unlockBtn) unlockBtn.hidden = false;
    const cfBox = document.getElementById('s3dConflictsBox');
    if (cfBox) {
      cfBox.innerHTML = conflictsListHtml(liveSpec.conflicts);
      cfBox.hidden = !liveSpec.conflicts.length;
    }
    const chipsBox = document.getElementById('s3dCamChips');
    if (chipsBox) {
      chipsBox.innerHTML = cameraHudChipsHtml(liveSpec, comp, a.stageFocusUid);
    }
    const sumEl = document.querySelector('.draw-side .panel-head .sub');
    if (sumEl && typeof asmSummaryText === 'function') {
      sumEl.textContent = asmSummaryText();
    }
  }
  return { extraCleaned, liveSpec };
}
