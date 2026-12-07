// 常驻 3D WebGL 摄影棚运行时 + 60fps 动态 45° 骨骼折线引线 + 按需休眠引擎。
//
// 设计要点：
//   1. 单例保活：WebGLRenderer 与 <canvas> 全局仅创建一次。draw 视图刷新 DOM 时，
//      直接将常驻 island 节点无损挂回新槽位，杜绝 WebGL 上下文重建与画面闪烁。
//   2. 按需休眠（Zero Idle GPU）：相机、骨骼四元数与四灯色温插值收敛后自动停止 rAF，
//      空闲时 GPU 占用严格为 0%，绝不与后台 ComfyUI 跑图争抢 RTX 3060 Ti 算力。
//   3. 双向同步：拖拽/滚轮实时回调重写构图词汇；外部选词/锁回/悬停卡片实时触发平滑飞控。

import {
  DEFAULT_CAMERA,
  cameraToCompositionTags,
  compileWorkspaceToStageSpec,
  drawDetailToStageAssembly,
  normalizeCamera,
  solveHeadGazeAngles,
  wrapDeg180,
} from './lexicon_space.js';
import { applyActorSpec, createStageActor, stepActorAnimation } from './rig_actor.js';

let runtime = null;

function createBackdropTexture(THREE, topHex, botHex) {
  const c = document.createElement('canvas');
  c.width = 64;
  c.height = 128;
  const ctx = c.getContext('2d');
  const grad = ctx.createLinearGradient(0, 0, 0, 128);
  grad.addColorStop(0, topHex || '#1e293b');
  grad.addColorStop(1, botHex || '#0f172a');
  ctx.fillStyle = grad;
  ctx.fillRect(0, 0, 64, 128);
  const tex = new THREE.CanvasTexture(c);
  tex.needsUpdate = true;
  return { canvas: c, ctx, tex };
}

function updateBackdropTexture(bd, topHex, botHex) {
  if (!bd || bd.lastKey === `${topHex}|${botHex}`) return;
  bd.lastKey = `${topHex}|${botHex}`;
  const grad = bd.ctx.createLinearGradient(0, 0, 0, 128);
  grad.addColorStop(0, topHex || '#1e293b');
  grad.addColorStop(1, botHex || '#0f172a');
  bd.ctx.fillStyle = grad;
  bd.ctx.fillRect(0, 0, 64, 128);
  bd.tex.needsUpdate = true;
}

function ensureStageRuntime(onUserCameraChange) {
  if (typeof window === 'undefined' || typeof document === 'undefined' || !window.THREE) {
    return null;
  }
  if (runtime) {
    if (onUserCameraChange) runtime.onUserCameraChange = onUserCameraChange;
    return runtime;
  }

  const THREE = window.THREE;
  const island = document.createElement('div');
  island.className = 'stage3d-island';

  const canvas = document.createElement('canvas');
  canvas.className = 'stage3d-canvas';
  canvas.setAttribute('aria-label', '3D 空间机位与角色整备舞台');
  island.appendChild(canvas);

  // 景别裁切取景线框（所见即出图画幅范围）
  const cropBox = document.createElement('div');
  cropBox.className = 'stage3d-crop-box';
  cropBox.innerHTML = '<span class="stage3d-crop-tag"></span>';
  island.appendChild(cropBox);

  // 卡片悬停空间透视浮标
  const previewBadge = document.createElement('div');
  previewBadge.className = 'stage3d-preview-badge';
  previewBadge.hidden = true;
  island.appendChild(previewBadge);

  let renderer = null;
  try {
    renderer = new THREE.WebGLRenderer({
      canvas,
      antialias: true,
      alpha: false,
      powerPreference: 'low-power',
    });
  } catch (_) {
    return null;
  }
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.shadowMap.enabled = true;
  if (THREE.PCFSoftShadowMap) renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  if (THREE.sRGBEncoding && 'outputEncoding' in renderer) {
    renderer.outputEncoding = THREE.sRGBEncoding;
  }

  const scene = new THREE.Scene();
  scene.background = new THREE.Color('#111722');
  scene.fog = new THREE.Fog('#111722', 78, 190);

  const camera = new THREE.PerspectiveCamera(30, 1, 0.2, 500);

  // ---- 四灯摄影棚系统（传承 vmd_studio STAGE_LIGHT_PROFILES 方向拓扑） ----
  const hemiLight = new THREE.HemisphereLight(0xbcd4ff, 0x2a2018, 0.88);
  scene.add(hemiLight);

  const keyLight = new THREE.DirectionalLight(0xffffff, 1.45);
  keyLight.position.set(18, 30, 24);
  keyLight.castShadow = true;
  keyLight.shadow.mapSize.set(1024, 1024);
  keyLight.shadow.camera.near = 6;
  keyLight.shadow.camera.far = 90;
  keyLight.shadow.camera.left = -16;
  keyLight.shadow.camera.right = 16;
  keyLight.shadow.camera.top = 24;
  keyLight.shadow.camera.bottom = -4;
  keyLight.shadow.bias = -0.0005;
  scene.add(keyLight);

  const fillLight = new THREE.DirectionalLight(0xcfe0ff, 0.42);
  fillLight.position.set(-22, 14, 18);
  scene.add(fillLight);

  const rimLight = new THREE.DirectionalLight(0x60a5fa, 0.68);
  rimLight.position.set(-6, 20, -24);
  scene.add(rimLight);

  // ---- 圆形舞台地面 + 刻度网格 + 远景背景画板 ----
  const groundMesh = new THREE.Mesh(
    new THREE.CircleGeometry(34, 48),
    new THREE.MeshStandardMaterial({ color: 0x1e293b, roughness: 0.88, metalness: 0.05 }),
  );
  groundMesh.rotation.x = -Math.PI / 2;
  groundMesh.receiveShadow = true;
  scene.add(groundMesh);

  const gridHelper = new THREE.GridHelper(44, 22, 0x3b5270, 0x243449);
  gridHelper.position.y = 0.02;
  scene.add(gridHelper);

  // 远景环境画板（视觉上位于 Z=-12 角色身后，直观对应 bg_tail 置尾不抢主体）
  const backdropTexObj = createBackdropTexture(THREE, '#1e293b', '#0f172a');
  const backdropGroup = new THREE.Group();
  const backdropPlane = new THREE.Mesh(
    new THREE.PlaneGeometry(24, 21),
    new THREE.MeshBasicMaterial({ map: backdropTexObj.tex, transparent: true, opacity: 0.86 }),
  );
  backdropPlane.position.set(0, 10.6, 0);
  const backdropBorder = new THREE.LineSegments(
    new THREE.EdgesGeometry(new THREE.PlaneGeometry(24.2, 21.2)),
    new THREE.LineBasicMaterial({ color: 0x475569, transparent: true, opacity: 0.65 }),
  );
  backdropBorder.position.copy(backdropPlane.position);
  backdropGroup.add(backdropPlane, backdropBorder);
  backdropGroup.position.set(0, 0, -11.5);
  scene.add(backdropGroup);

  const actorPool = [];
  const actorsRoot = new THREE.Group();
  scene.add(actorsRoot);

  const st = {
    THREE,
    island,
    canvas,
    cropBox,
    cropTagEl: cropBox.querySelector('.stage3d-crop-tag'),
    previewBadge,
    renderer,
    scene,
    camera,
    hemiLight,
    keyLight,
    fillLight,
    rimLight,
    groundMesh,
    gridHelper,
    backdropGroup,
    backdropTexObj,
    actorsRoot,
    actorPool,
    activeActorCount: 1,
    focusActorIdx: 0,
    curCam: { ...DEFAULT_CAMERA, targetY: 11.4 },
    targetCam: { ...DEFAULT_CAMERA, targetY: 11.4 },
    lastSpec: null,
    previewSpec: null,
    previewTitle: '',
    dragging: false,
    rafId: 0,
    lastW: 0,
    lastH: 0,
    onUserCameraChange: onUserCameraChange || null,
  };

  // ---- 视口自适应缩放 ----
  const fitSize = () => {
    const parent = island.parentElement;
    if (!parent) return;
    const rect = parent.getBoundingClientRect();
    const w = Math.max(140, Math.round(rect.width));
    const h = Math.max(180, Math.round(rect.height));
    if (w === st.lastW && h === st.lastH) return;
    st.lastW = w;
    st.lastH = h;
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
    wakeLoop();
  };

  if (typeof ResizeObserver !== 'undefined') {
    const ro = new ResizeObserver(() => fitSize());
    st.ro = ro;
  }

  // ---- 相机矩阵与景别裁切线框投影 ----
  const tmpVec = new THREE.Vector3();
  const tmpCamTarget = new THREE.Vector3();

  function applyCurrentCameraToThree() {
    const c = st.curCam;
    const yawRad = (c.yawDeg * Math.PI) / 180;
    const pitchRad = (c.pitchDeg * Math.PI) / 180;
    // Dolly-Zoom 视距微补偿：广角拉近、长焦拉远，保持角色主体在取景框内比例直觉一致
    const fovRatio = Math.tan((30 * Math.PI) / 360) / Math.tan((Math.max(14, c.fov) * Math.PI) / 360);
    const effDist = c.dist * Math.pow(fovRatio, 0.72);

    const cx = effDist * Math.cos(pitchRad) * Math.sin(yawRad);
    const cy = c.targetY + effDist * Math.sin(pitchRad);
    const cz = effDist * Math.cos(pitchRad) * Math.cos(yawRad);

    camera.position.set(cx, cy, cz);
    tmpCamTarget.set(0, c.targetY, 0);
    camera.up.set(0, 1, 0);
    camera.lookAt(tmpCamTarget);
    if (Math.abs(c.rollDeg) > 0.2) {
      camera.rotateZ((c.rollDeg * Math.PI) / 180);
    }
    if (Math.abs(camera.fov - c.fov) > 0.05) {
      camera.fov = c.fov;
      camera.updateProjectionMatrix();
    }
    camera.updateMatrixWorld();
  }

  function updateCropOverlay(spec) {
    if (!spec || !st.lastW || !st.lastH) return;
    const [yMin, yMax] = spec.camTags.cropY || [5.6, 18.4];
    tmpVec.set(0, yMax, 0).project(camera);
    const topPx = clampPx(((1 - tmpVec.y) * 0.5) * st.lastH, 8, st.lastH - 36);
    tmpVec.set(0, yMin, 0).project(camera);
    const botPx = clampPx(((1 - tmpVec.y) * 0.5) * st.lastH, topPx + 34, st.lastH - 8);
    const padX = Math.round(st.lastW * 0.12);
    cropBox.style.top = `${Math.round(topPx)}px`;
    cropBox.style.height = `${Math.round(botPx - topPx)}px`;
    cropBox.style.left = `${padX}px`;
    cropBox.style.right = `${padX}px`;
    const hasClash = (spec.conflicts || []).some((cf) => cf.code === 'framing_clash' || cf.code === 'foot_crop_clash');
    cropBox.classList.toggle('is-clash', hasClash);
    if (st.cropTagEl) {
      st.cropTagEl.textContent = spec.noHumans ? '纯远景画幅' : `取景 · ${spec.camTags.framingLabel}`;
    }
  }

  function clampPx(v, lo, hi) {
    return Math.max(lo, Math.min(hi, v));
  }

  // ---- 60fps 动态 45° 折线引线重绘（零文字遮挡 · 背向自动变虚线） ----
  const camDirTmp = new THREE.Vector3();
  const anchorWorldTmp = new THREE.Vector3();

  function updateLeaderLines() {
    const wb = island.closest('.s3d-workbench');
    if (!wb) return;
    const svg = wb.querySelector('.s3d-leaders-svg');
    if (!svg) return;
    const spec = st.previewSpec || st.lastSpec;
    if (!spec || spec.noHumans || st.activeActorCount === 0) {
      svg.innerHTML = '';
      return;
    }
    const focusIdx = Math.min(st.focusActorIdx, st.activeActorCount - 1);
    const actorObj = st.actorPool[focusIdx];
    if (!actorObj) {
      svg.innerHTML = '';
      return;
    }

    const wbRect = wb.getBoundingClientRect();
    const cRect = canvas.getBoundingClientRect();
    if (wbRect.width < 40 || cRect.width < 40) return;

    svg.setAttribute('viewBox', `0 0 ${Math.round(wbRect.width)} ${Math.round(wbRect.height)}`);
    camera.getWorldPosition(camDirTmp);

    const railCards = wb.querySelectorAll('.s3d-rail-card[data-rail-key]');
    const paths = [];

    railCards.forEach((cardEl) => {
      const key = cardEl.dataset.railKey;
      const side = cardEl.dataset.railSide; // 'l' | 'r'
      const mode = cardEl.dataset.slotMode || 'off';
      const anchorObj = actorObj.anchors[key];
      if (!anchorObj) return;

      const cardRect = cardEl.getBoundingClientRect();
      const rx = side === 'l' ? (cardRect.right - wbRect.left) : (cardRect.left - wbRect.left);
      const ry = (cardRect.top + cardRect.height * 0.5) - wbRect.top;

      anchorObj.getWorldPosition(anchorWorldTmp);
      // 判定锚点是否转到了角色身体背面（相对角色中心与相机连线）
      const actorCenterZ = actorObj.root.position.z;
      const toCamZ = camDirTmp.z - actorCenterZ;
      const toAnchorZ = anchorWorldTmp.z - actorCenterZ;
      const toCamX = camDirTmp.x - actorObj.root.position.x;
      const toAnchorX = anchorWorldTmp.x - actorObj.root.position.x;
      const dot = toCamX * toAnchorX + toCamZ * toAnchorZ;
      const occluded = key !== 'role' && dot < -0.35;

      tmpVec.copy(anchorWorldTmp).project(camera);
      const bx = (cRect.left - wbRect.left) + (tmpVec.x * 0.5 + 0.5) * cRect.width;
      const by = (cRect.top - wbRect.top) + (-tmpVec.y * 0.5 + 0.5) * cRect.height;

      // 45° 工业折线引线（从导轨内侧先水平伸出，再以 45° 斜角精准命中骨骼点）
      const dy = by - ry;
      const dirX = side === 'l' ? 1 : -1;
      const totalDx = (bx - rx) * dirX;
      const diagSpan = Math.min(Math.abs(dy), Math.max(8, totalDx - 10));
      const elbowX = bx - dirX * diagSpan;

      const dPath = `M ${rx.toFixed(1)} ${ry.toFixed(1)} L ${elbowX.toFixed(1)} ${ry.toFixed(1)} L ${bx.toFixed(1)} ${by.toFixed(1)}`;
      const cls = `s3d-leader m-${mode}${occluded ? ' is-occluded' : ''}${cardEl.classList.contains('is-open') ? ' is-active' : ''}`;
      paths.push(`<path class="${cls}" d="${dPath}"/>`);
      paths.push(`<circle class="s3d-joint-dot m-${mode}${occluded ? ' is-occluded' : ''}" cx="${bx.toFixed(1)}" cy="${by.toFixed(1)}" r="${mode === 'off' ? '2.2' : '3.3'}"/>`);
    });

    svg.innerHTML = paths.join('');
  }

  // ---- 帧渲染与静止自动休眠循环 ----
  function tick() {
    st.rafId = 0;
    if (!island.isConnected) return;

    const alpha = st.dragging ? 0.45 : 0.18;
    let maxDelta = 0;

    // 相机五维平滑追赶（处理 yaw ±180 环绕最短弧，O(1) 有限数浮点安全归约）
    const dYaw = wrapDeg180(st.targetCam.yawDeg - st.curCam.yawDeg);
    st.curCam.yawDeg = wrapDeg180(st.curCam.yawDeg + dYaw * alpha);

    for (const k of ['pitchDeg', 'dist', 'fov', 'rollDeg', 'targetY']) {
      const d = st.targetCam[k] - st.curCam[k];
      st.curCam[k] += d * alpha;
      maxDelta = Math.max(maxDelta, Math.abs(d));
    }
    maxDelta = Math.max(maxDelta, Math.abs(dYaw));

    // 推进所有激活角色的骨骼四元数插值
    for (let i = 0; i < st.activeActorCount; i += 1) {
      const actorDiff = stepActorAnimation(st.actorPool[i], 0.20);
      maxDelta = Math.max(maxDelta, actorDiff * 20);
    }

    // 远景画板位置平滑过渡（无人物时前移放大做主角，有人物时退居 Z=-11.5 置尾层）
    const activeSpec = st.previewSpec || st.lastSpec;
    const targetBgZ = activeSpec?.noHumans ? 0 : -11.5;
    const dBgZ = targetBgZ - backdropGroup.position.z;
    backdropGroup.position.z += dBgZ * 0.18;
    maxDelta = Math.max(maxDelta, Math.abs(dBgZ));

    applyCurrentCameraToThree();
    renderer.render(scene, camera);
    updateCropOverlay(activeSpec);
    updateLeaderLines();

    if (st.dragging || maxDelta > 0.04) {
      st.rafId = requestAnimationFrame(tick);
    }
  }

  function wakeLoop() {
    if (!st.rafId && island.isConnected) {
      st.rafId = requestAnimationFrame(tick);
    }
  }

  st.wakeLoop = wakeLoop;
  st.fitSize = fitSize;

  // ---- 鼠标拖拽 / 滚轮 / 双击实时交互（「我转了，词汇对应变」） ----
  let lastX = 0;
  let lastY = 0;
  let movedDist = 0;

  function refreshLiveGazeDuringDrag() {
    const spec = st.lastSpec;
    if (!spec || !spec.actors.length) return;
    spec.actors.forEach((ac, idx) => {
      const actorObj = st.actorPool[idx];
      if (!actorObj) return;
      const gaze = solveHeadGazeAngles(st.targetCam.yawDeg, st.targetCam.pitchDeg, ac.position.bodyYawDeg, {
        gazeAway: ac.features.gazeAway,
        preferLookBack: ac.pose.key === 'looking_back',
      });
      ac.gaze = gaze;
      applyActorSpec(THREE, actorObj, ac, idx === st.focusActorIdx);
    });
  }

  function emitManualCamera(phase) {
    const norm = normalizeCamera(st.targetCam);
    const keepLB = (st.lastSpec?.actors || []).some((a) => a.pose.key === 'looking_back');
    const camTags = cameraToCompositionTags(norm, { keepLookingBack: keepLB });
    st.targetCam.targetY = camTags.targetY;
    if (st.lastSpec) {
      st.lastSpec.camera = { ...norm };
      st.lastSpec.camTags = camTags;
    }
    refreshLiveGazeDuringDrag();
    if (typeof st.onUserCameraChange === 'function') {
      const res = st.onUserCameraChange(norm, camTags, phase);
      if (res && res.liveSpec && st.lastSpec) {
        st.lastSpec.conflicts = res.liveSpec.conflicts;
      }
    }
    wakeLoop();
  }

  canvas.addEventListener('pointerdown', (e) => {
    if (e.button !== 0) return;
    st.dragging = true;
    st.previewSpec = null;
    previewBadge.hidden = true;
    lastX = e.clientX;
    lastY = e.clientY;
    movedDist = 0;
    canvas.setPointerCapture?.(e.pointerId);
    canvas.classList.add('is-grabbing');
    wakeLoop();
  });

  canvas.addEventListener('pointermove', (e) => {
    if (!st.dragging) return;
    const dx = e.clientX - lastX;
    const dy = e.clientY - lastY;
    lastX = e.clientX;
    lastY = e.clientY;
    movedDist += Math.hypot(dx, dy);
    if (movedDist < 1.5) return;

    if (e.shiftKey) {
      st.targetCam.rollDeg = Math.max(-25, Math.min(25, st.targetCam.rollDeg + dx * 0.22));
    } else {
      st.targetCam.yawDeg = wrapDeg180(st.targetCam.yawDeg - dx * 0.65);
      st.targetCam.pitchDeg = Math.max(-52, Math.min(62, st.targetCam.pitchDeg + dy * 0.48));
    }
    emitManualCamera('drag');
  });

  const endDrag = (e) => {
    if (!st.dragging) return;
    st.dragging = false;
    canvas.releasePointerCapture?.(e.pointerId);
    canvas.classList.remove('is-grabbing');
    if (movedDist >= 2) {
      emitManualCamera('commit');
    }
    wakeLoop();
  };
  canvas.addEventListener('pointerup', endDrag);
  canvas.addEventListener('pointercancel', endDrag);

  canvas.addEventListener('wheel', (e) => {
    e.preventDefault();
    st.previewSpec = null;
    previewBadge.hidden = true;
    const factor = Math.exp(e.deltaY * 0.0011);
    st.targetCam.dist = Math.max(17, Math.min(86, st.targetCam.dist * factor));
    emitManualCamera('commit');
  }, { passive: false });

  canvas.addEventListener('dblclick', () => {
    Object.assign(st.targetCam, DEFAULT_CAMERA, { targetY: 11.4 });
    emitManualCamera('commit');
  });

  // WebGL 上下文被系统/跑图抢占时的优雅保护与自动恢复
  canvas.addEventListener('webglcontextlost', (e) => {
    e.preventDefault();
    st.dragging = false;
    if (st.rafId) {
      cancelAnimationFrame(st.rafId);
      st.rafId = 0;
    }
  });
  canvas.addEventListener('webglcontextrestored', () => {
    st.lastW = 0;
    st.lastH = 0;
    fitSize();
    wakeLoop();
  });

  st.emitManualCamera = emitManualCamera;
  runtime = st;
  return st;
}

function applySpecToScene(st, spec, opts = {}) {
  const { THREE } = st;
  const isPreview = !!opts.isPreview;
  // 1. 应用目标相机
  st.targetCam = {
    ...spec.camera,
    targetY: spec.noHumans ? 10.5 : (spec.camTags.targetY || 11.4),
  };

  // 2. 应用四灯摄影棚色温与远景画板渐变
  const m = spec.lightMood;
  st.scene.background.set(m.bgHex);
  if (st.scene.fog) st.scene.fog.color.set(m.bgHex);
  st.hemiLight.color.setHex(m.hemiSky);
  st.hemiLight.groundColor.setHex(m.hemiGround);
  st.hemiLight.intensity = m.hemiIntensity;
  st.keyLight.color.setHex(m.keyColor);
  st.keyLight.intensity = m.keyIntensity;
  st.fillLight.color.setHex(m.fillColor);
  st.fillLight.intensity = m.fillIntensity;
  st.rimLight.color.setHex(m.rimColor);
  st.rimLight.intensity = m.rimIntensity;
  updateBackdropTexture(st.backdropTexObj, m.backdropTop, m.backdropBot);

  // 3. 同步角色池实例数量与骨骼母姿态（预览时不篡改用户的 P1/P2 焦点索引）
  const need = spec.actors.length;
  while (st.actorPool.length < need) {
    const actor = createStageActor(THREE);
    st.actorPool.push(actor);
    st.actorsRoot.add(actor.root);
  }
  st.activeActorCount = need;
  if (!isPreview && st.focusActorIdx >= Math.max(1, need)) {
    st.focusActorIdx = 0;
  }
  const effFocus = Math.min(st.focusActorIdx, Math.max(0, need - 1));

  st.actorPool.forEach((actorObj, idx) => {
    if (idx < need) {
      actorObj.root.visible = true;
      applyActorSpec(THREE, actorObj, spec.actors[idx], idx === effFocus);
    } else {
      actorObj.root.visible = false;
    }
  });

  st.wakeLoop();
}

/**
 * 在 draw 视图渲染完成后调用：将常驻 WebGL 岛屿无损挂入 `.s3d-viewport-host`，
 * 并按最新 `state` 触发「词汇 → 空间」平滑飞控更新。
 */
export function mountAndSyncStage3D(state, callbacks = {}) {
  if (typeof document === 'undefined') return;
  const host = document.querySelector('.s3d-viewport-host');
  if (!host) return;

  const st = ensureStageRuntime(callbacks.onUserCameraChange);
  if (!st) {
    host.innerHTML = '<div class="s3d-fallback">当前浏览器环境未启用 WebGL，可点右上角切回 2D 面板</div>';
    return;
  }

  if (st.island.parentElement !== host) {
    st.ro?.disconnect();
    host.replaceChildren(st.island);
    st.lastW = 0;
    st.lastH = 0;
    st.ro?.observe(host);
  }

  const profile = (state.profiles || []).find((p) => String(p.id) === String(state.form?.gen_profile_id || ''));
  const focusUid = Number(state.assembly?.stageFocusUid || 0);
  const pIdx = (state.assembly?.people || []).findIndex((p) => p.uid === focusUid);
  st.focusActorIdx = pIdx >= 0 ? pIdx : 0;

  const spec = compileWorkspaceToStageSpec(state.assembly, {
    profilePositive: profile?.positive || '',
    facets: state.facets || {},
    bgTail: state.form?.bgTail !== false,
    fallbackCamera: state.assembly?.stageCam || st.targetCam,
  });

  st.lastSpec = spec;
  st.previewSpec = null;
  st.previewBadge.hidden = true;
  st.fitSize();
  applySpecToScene(st, spec);
}

/** 抽卡台重绘或切换至其他路由前摘下常驻 WebGL 节点并彻底断开观察器与 rAF，保证零泄漏、零后台空转。 */
export function detachStage3DBeforeSwap() {
  if (!runtime) return;
  runtime.ro?.disconnect();
  if (runtime.rafId) {
    cancelAnimationFrame(runtime.rafId);
    runtime.rafId = 0;
  }
  runtime.dragging = false;
  runtime.previewSpec = null;
  if (runtime.previewBadge) runtime.previewBadge.hidden = true;
  runtime.canvas?.classList.remove('is-grabbing');
  if (runtime.island?.parentElement) {
    runtime.island.remove();
  }
}

/** 通过相机快捷预设按钮直接驱动 3D 镜头并回写构图词。 */
export function setStage3DCameraPreset(patch) {
  if (!runtime) return;
  runtime.previewSpec = null;
  runtime.previewBadge.hidden = true;
  if (patch === 'reset') {
    Object.assign(runtime.targetCam, DEFAULT_CAMERA, { targetY: 11.4 });
  } else if (patch === 'dutch-toggle') {
    runtime.targetCam.rollDeg = Math.abs(runtime.targetCam.rollDeg) >= 8 ? 0 : 15;
  } else if (patch === 'fov-cycle') {
    const cur = runtime.targetCam.fov;
    runtime.targetCam.fov = cur <= 20 ? 30 : (cur >= 46 ? 18 : 50);
  } else if (patch && typeof patch === 'object') {
    Object.assign(runtime.targetCam, patch);
  }
  runtime.emitManualCamera('commit');
}

/** 鼠标悬停/离开右侧结果卡时，在 3D 舞台实时透视该抽的空间构图与姿态。 */
export function previewDrawOnStage3D(drawObj, state) {
  if (!runtime || !runtime.island.isConnected || runtime.dragging) return;
  if (!drawObj) {
    if (!runtime.previewSpec) return;
    runtime.previewSpec = null;
    runtime.previewBadge.hidden = true;
    if (runtime.lastSpec) applySpecToScene(runtime, runtime.lastSpec);
    return;
  }
  const virtualAsm = drawDetailToStageAssembly(drawObj.detail);
  const profile = (state?.profiles || []).find((p) => String(p.id) === String(state?.form?.gen_profile_id || ''));
  const spec = compileWorkspaceToStageSpec(virtualAsm, {
    profilePositive: profile?.positive || '',
    bgTail: state?.form?.bgTail !== false,
    fallbackCamera: DEFAULT_CAMERA,
  });
  runtime.previewSpec = spec;
  runtime.previewBadge.textContent = `👁 空间透视 · 第 ${drawObj.idx ?? '?'} 抽`;
  runtime.previewBadge.hidden = false;
  applySpecToScene(runtime, spec, { isPreview: true });
}
