// 双向空间语义编译引擎（纯函数 · 零 DOM / 零外部状态依赖）。
//
// 核心职责：
//   1. 正向（空间 → 词汇）：将 3D 轨道相机的五维姿态 (yaw, pitch, dist, fov, roll)
//      确定性编译为 Danbooru 标准构图/视角/景别/焦段 Tag，并提供「同维原位替换」
//      (rewriteTagsWithCamera)——转动镜头时自动替换旧视角词、保留非机位特效词。
//   2. 逆向（词汇 → 空间）：从当前装配面板 (scene + people + facets) 与预设前缀中，
//      解析出 L1（相机目标飞控、多人防碰撞站位、预设/槽位空间冲突预警）与
//      L2（10 套关节骨骼母姿态、机位感知眼神追焦、发长/发色/裙装/羽翼全息特征、四灯色温）。

export const DEFAULT_CAMERA = Object.freeze({
  yawDeg: 22,
  pitchDeg: 8,
  dist: 42,
  fov: 30,
  rollDeg: 0,
});

function clamp(v, lo, hi) {
  const n = Number(v);
  if (!Number.isFinite(n)) return lo;
  return Math.max(lo, Math.min(hi, n));
}

export function wrapDeg180(deg) {
  const n = Number(deg);
  if (!Number.isFinite(n)) return 0;
  let d = ((n + 180) % 360 + 360) % 360 - 180;
  if (d === -180) d = 180;
  return d;
}

export function normYaw(deg) {
  return Math.round(wrapDeg180(deg));
}

/** 归一化相机五维参数，防止越界或 NaN。 */
export function normalizeCamera(cam = {}) {
  return {
    yawDeg: normYaw(cam.yawDeg ?? DEFAULT_CAMERA.yawDeg),
    pitchDeg: Math.round(clamp(cam.pitchDeg ?? DEFAULT_CAMERA.pitchDeg, -55, 65)),
    dist: Math.round(clamp(cam.dist ?? DEFAULT_CAMERA.dist, 16, 92) * 10) / 10,
    fov: Math.round(clamp(cam.fov ?? DEFAULT_CAMERA.fov, 14, 62)),
    rollDeg: Math.round(clamp(cam.rollDeg ?? DEFAULT_CAMERA.rollDeg, -25, 25)),
  };
}

// ---------------- L1 正向：三维相机 → 构图词汇 ----------------

export const FRAMING_SPECS = Object.freeze([
  { key: 'closeup', maxDist: 23.5, tag: 'close-up, portrait', zh: '面部特写', cropY: [13.4, 18.2], targetY: 15.6 },
  { key: 'upper', maxDist: 34.5, tag: 'upper body', zh: '上半身', cropY: [9.6, 18.3], targetY: 13.6 },
  { key: 'cowboy', maxDist: 48.5, tag: 'cowboy shot', zh: '七分身立绘', cropY: [5.6, 18.4], targetY: 11.4 },
  { key: 'full', maxDist: 68.5, tag: 'full body', zh: '全身入画', cropY: [-0.2, 18.5], targetY: 9.2 },
  { key: 'wide', maxDist: 999, tag: 'full body, wide shot', zh: '远景全身', cropY: [-0.8, 19.5], targetY: 9.0 },
]);

export function resolveFramingByDist(dist) {
  const d = clamp(dist ?? DEFAULT_CAMERA.dist, 16, 92);
  return FRAMING_SPECS.find((s) => d <= s.maxDist) || FRAMING_SPECS[3];
}

/**
 * 将三维相机状态编译为结构化构图 Tag 与双语芯片。
 * opts.keepLookingBack: 当人物动作本身带 looking back 时，大背角仍保留回眸词。
 */
export function cameraToCompositionTags(rawCam = {}, opts = {}) {
  const cam = normalizeCamera(rawCam);
  const absYaw = Math.abs(cam.yawDeg);
  const tags = [];
  const chips = [];

  // 1. 水平方位角 (Azimuth)
  let azEn = 'front view';
  let azZh = '正视';
  if (absYaw <= 22) {
    azEn = 'front view';
    azZh = '正视';
  } else if (absYaw <= 68) {
    azEn = 'three-quarter view';
    azZh = cam.yawDeg >= 0 ? '右前 3/4 侧' : '左前 3/4 侧';
  } else if (absYaw <= 118) {
    azEn = 'from side, profile';
    azZh = cam.yawDeg >= 0 ? '右侧面' : '左侧面';
  } else if (absYaw <= 154 || opts.keepLookingBack) {
    azEn = 'from behind, looking back';
    azZh = '背影回眸';
  } else {
    azEn = 'from behind';
    azZh = '纯背影';
  }
  azEn.split(',').forEach((t) => tags.push(t.trim()));
  chips.push({ dim: 'azimuth', en: azEn, zh: azZh });

  // 2. 垂直俯仰角 (Elevation)
  let elEn = '';
  let elZh = '平视';
  if (cam.pitchDeg >= 42) {
    elEn = "from above, bird's-eye view";
    elZh = '高空鸟瞰';
  } else if (cam.pitchDeg >= 20) {
    elEn = 'from above, high angle';
    elZh = '高机位俯拍';
  } else if (cam.pitchDeg <= -38) {
    elEn = "from below, worm's-eye view";
    elZh = '极低仰拍';
  } else if (cam.pitchDeg <= -16) {
    elEn = 'from below, low angle';
    elZh = '低机位仰拍';
  } else {
    elEn = '';
    elZh = '平视基准';
  }
  if (elEn) elEn.split(',').forEach((t) => tags.push(t.trim()));
  chips.push({ dim: 'elevation', en: elEn || 'eye level', zh: elZh });

  // 3. 景别视距 (Framing)
  const framing = resolveFramingByDist(cam.dist);
  framing.tag.split(',').forEach((t) => tags.push(t.trim()));
  chips.push({ dim: 'framing', en: framing.tag, zh: framing.zh });

  // 4. 镜头焦段 (Focal / FOV)
  if (cam.fov >= 46) {
    tags.push('wide-angle lens');
    chips.push({ dim: 'focal', en: 'wide-angle lens', zh: '广角透视' });
  } else if (cam.fov <= 20) {
    tags.push('telephoto lens');
    chips.push({ dim: 'focal', en: 'telephoto lens', zh: '长焦人像' });
  }

  // 5. 荷兰角滚转 (Roll)
  if (Math.abs(cam.rollDeg) >= 8) {
    tags.push('dutch angle');
    chips.push({ dim: 'roll', en: 'dutch angle', zh: `倾斜 ${cam.rollDeg > 0 ? '+' : ''}${cam.rollDeg}°` });
  }

  const uniq = [...new Set(tags.filter(Boolean))];
  return {
    camera: cam,
    tags: uniq,
    tagString: uniq.join(', '),
    chips,
    framingKey: framing.key,
    framingLabel: framing.zh,
    cropY: framing.cropY,
    targetY: framing.targetY,
  };
}

// 属于相机机位五维的受控同义词集合（用于转动 3D 镜头时原位剥离旧机位词，保留非机位特效词）
const CAMERA_MANAGED_TAG_SET = new Set([
  'front view', 'facing viewer', 'straight-on',
  'three-quarter view', 'three sided view', 'looking to the side',
  'from side', 'profile', 'sideways',
  'from behind', 'back focus',
  'from above', 'high angle', "bird's-eye view", 'aerial view',
  'eye level',
  'from below', 'low angle', "worm's-eye view",
  'close-up', 'face', 'portrait', 'headshot',
  'upper body', 'bust', 'cropped torso',
  'cowboy shot', 'cropped legs',
  'full body', 'wide shot', 'very wide shot', 'panorama',
  'dutch angle', 'tilted frame', 'rotated',
  'wide-angle lens', 'wide-angle', 'telephoto lens', 'telephoto', 'fisheye',
  '14mm', '18mm', '24mm', '35mm', '50mm', '85mm', '100mm', '200mm', '300mm', '400mm', '11-24mm', '16-35mm',
]);

function splitCleanTags(str) {
  return String(str || '')
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean);
}

function normTagKey(tag) {
  return String(tag || '')
    .trim()
    .toLowerCase()
    .replace(/^\(+|\)+$/g, '')
    .replace(/:\s*[\d.]+\s*$/, '')
    .replace(/_/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
}

/** 剥离字符串中属于三维相机控制维度的旧词，原样保留光影/特效等非相机词。 */
export function stripManagedCameraTags(tagStr, opts = {}) {
  const dropLookingBack = !!opts.dropLookingBack;
  return splitCleanTags(tagStr).filter((raw) => {
    const k = normTagKey(raw);
    if (CAMERA_MANAGED_TAG_SET.has(k)) return false;
    if (/^(?:canon ef\s+)?\d+(?:-\d+)?mm$/.test(k)) return false;
    if (dropLookingBack && (k === 'looking back' || k === 'over shoulder')) return false;
    return true;
  });
}

/**
 * 「我转了，词汇对应变」：将最新 3D 相机解算词与原构图槽的非机位修饰词无损合并。
 */
export function rewriteTagsWithCamera(existingTagStr, camResult) {
  const absYaw = Math.abs(camResult?.camera?.yawDeg ?? 0);
  const kept = stripManagedCameraTags(existingTagStr, { dropLookingBack: absYaw <= 105 });
  const next = [...(camResult?.tags || []), ...kept];
  const seen = new Set();
  const out = [];
  for (const t of next) {
    const k = normTagKey(t);
    if (!k || seen.has(k)) continue;
    seen.add(k);
    out.push(t);
  }
  return out.join(', ');
}

// ---------------- L1 & L2 逆向：词汇 → 三维空间机位、骨骼姿态与光影 ----------------

function slotActiveText(slotCfg) {
  if (!slotCfg || slotCfg.mode === 'off') return '';
  if (slotCfg.mode === 'random') return '';
  return [slotCfg.free, slotCfg.tags, slotCfg.pick].filter(Boolean).join(', ');
}

function hasAny(haystack, patterns) {
  for (const p of patterns) {
    if (typeof p === 'string') {
      if (haystack.includes(p)) return true;
    } else if (p.test(haystack)) {
      return true;
    }
  }
  return false;
}

/** 从任意 tag 集合解析其中隐含的相机维度信号（未提及的维度返回 null）。 */
export function extractCameraSignalsFromText(rawText) {
  const text = ' ' + splitCleanTags(rawText).map(normTagKey).join(' , ') + ' ';
  const sig = {
    yawDeg: null,
    pitchDeg: null,
    dist: null,
    fov: null,
    rollDeg: null,
    framingKey: null,
    lookingBack: false,
    footFocus: false,
  };

  if (hasAny(text, [' looking back ', ' over shoulder '])) sig.lookingBack = true;
  if (hasAny(text, [' foot focus ', ' feet ', ' upskirt ', ' lower body '])) sig.footFocus = true;

  // 水平方位
  if (hasAny(text, [' from behind ', ' back focus '])) {
    sig.yawDeg = sig.lookingBack ? 138 : 172;
  } else if (hasAny(text, [' from side ', ' profile ', ' sideways '])) {
    sig.yawDeg = 88;
  } else if (hasAny(text, [' three-quarter view ', ' looking to the side '])) {
    sig.yawDeg = 38;
  } else if (hasAny(text, [' front view ', ' facing viewer ', ' straight-on '])) {
    sig.yawDeg = 0;
  } else if (sig.lookingBack) {
    sig.yawDeg = 136;
  }

  // 垂直俯仰
  if (hasAny(text, [" bird's-eye view ", ' aerial view '])) {
    sig.pitchDeg = 48;
  } else if (hasAny(text, [' from above ', ' high angle '])) {
    sig.pitchDeg = 28;
  } else if (hasAny(text, [" worm's-eye view ", ' upskirt '])) {
    sig.pitchDeg = -40;
  } else if (hasAny(text, [' from below ', ' low angle '])) {
    sig.pitchDeg = -25;
  } else if (hasAny(text, [' eye level '])) {
    sig.pitchDeg = 6;
  }

  // 景别距离
  if (hasAny(text, [' close-up ', ' face ', ' headshot '])) {
    sig.dist = 20;
    sig.framingKey = 'closeup';
  } else if (hasAny(text, [' upper body ', ' portrait ', ' bust ', ' cropped torso '])) {
    sig.dist = 29;
    sig.framingKey = 'upper';
  } else if (hasAny(text, [' cowboy shot ', ' cropped legs '])) {
    sig.dist = 41;
    sig.framingKey = 'cowboy';
  } else if (hasAny(text, [' very wide shot ', ' panorama '])) {
    sig.dist = 78;
    sig.framingKey = 'wide';
  } else if (hasAny(text, [' wide shot '])) {
    sig.dist = 72;
    sig.framingKey = 'wide';
  } else if (hasAny(text, [' full body '])) {
    sig.dist = 56;
    sig.framingKey = 'full';
  }

  // 焦段透视
  if (hasAny(text, [' fisheye ', ' 14mm ', ' 16-35mm ', ' 11-24mm ', ' 18mm ', ' 24mm ', ' wide-angle '])) {
    sig.fov = 50;
  } else if (hasAny(text, [' 85mm ', ' 100mm ', ' 200mm ', ' 300mm ', ' 400mm ', ' telephoto '])) {
    sig.fov = 18;
  } else if (hasAny(text, [' 35mm ', ' 50mm '])) {
    sig.fov = 30;
  }

  // 荷兰角
  if (hasAny(text, [' dutch angle ', ' tilted frame ', ' rotated '])) {
    sig.rollDeg = 15;
  }

  return sig;
}

// 10 套核心关节母姿态表（与 vmd_studio g2f 27 骨局部欧拉角 [rx, ry, rz] 弧度严格对齐）
export const POSE_PRESETS = Object.freeze({
  stand_neutral: {
    key: 'stand_neutral',
    label: '自然站姿',
    rootYOffset: 0,
    showSeat: false,
    bones: {
      '腰': [0, 0.05, 0],
      '上半身': [-0.03, -0.04, 0],
      '左腕': [0.02, 0, -0.18],
      '左ひじ': [-0.14, 0, 0],
      '右腕': [0.02, 0, 0.18],
      '右ひじ': [-0.14, 0, 0],
      '左足': [-0.03, 0, 0.04],
      '右足': [0.03, 0, -0.04],
    },
  },
  stand_sheet: {
    key: 'stand_sheet',
    label: '立绘展臂基准',
    rootYOffset: 0,
    showSeat: false,
    bones: {
      '腰': [0, 0, 0],
      '上半身': [-0.02, 0, 0],
      '左腕': [0, 0, -0.42],
      '左ひじ': [-0.08, 0, -0.08],
      '右腕': [0, 0, 0.42],
      '右ひじ': [-0.08, 0, 0.08],
      '左足': [0, 0, 0.06],
      '右足': [0, 0, -0.06],
    },
  },
  looking_back: {
    key: 'looking_back',
    label: '越肩回眸',
    rootYOffset: 0,
    showSeat: false,
    bones: {
      '腰': [0, 0.28, 0],
      '上半身': [0.04, 0.26, -0.04],
      '上半身2': [0.03, 0.22, 0],
      '左腕': [0.14, 0, -0.22],
      '左ひじ': [-0.32, 0, 0],
      '右腕': [-0.12, 0, 0.26],
      '右ひじ': [-0.22, 0, 0],
      '左足': [-0.08, 0, 0.04],
      '右足': [0.10, 0, -0.05],
    },
  },
  hands_on_hips: {
    key: 'hands_on_hips',
    label: '自信叉腰',
    rootYOffset: 0,
    showSeat: false,
    bones: {
      '腰': [0, 0.12, 0.08],
      '上半身': [-0.06, -0.08, -0.06],
      '左腕': [0.12, -0.25, -0.58],
      '左ひじ': [-0.18, 0.35, 1.18],
      '右腕': [0.12, 0.25, 0.58],
      '右ひじ': [-0.18, -0.35, -1.18],
      '左足': [-0.05, 0, 0.09],
      '右足': [0.06, 0, -0.04],
      '右ひざ': [0.14, 0, 0],
    },
  },
  arms_crossed: {
    key: 'arms_crossed',
    label: '抱臂审视',
    rootYOffset: 0,
    showSeat: false,
    bones: {
      '腰': [0, -0.10, 0],
      '上半身': [-0.05, 0.08, 0],
      '左腕': [-0.58, -0.35, -0.15],
      '左ひじ': [-0.35, 0.85, 0.95],
      '右腕': [-0.58, 0.35, 0.15],
      '右ひじ': [-0.35, -0.85, -0.95],
      '左足': [0, 0, 0.05],
      '右足': [0.04, 0, -0.06],
    },
  },
  reach_v: {
    key: 'reach_v',
    label: '抬手互动 / 比耶',
    rootYOffset: 0,
    showSeat: false,
    bones: {
      '腰': [0, 0.08, -0.05],
      '上半身': [-0.04, -0.06, 0.06],
      '右腕': [-0.85, 0.22, 0.35],
      '右ひじ': [-1.15, -0.25, -0.35],
      '左腕': [0.08, 0, -0.28],
      '左ひじ': [-0.25, 0, 0],
      '左足': [-0.04, 0, 0.06],
      '右足': [0.08, 0, -0.06],
    },
  },
  sitting: {
    key: 'sitting',
    label: '屈膝坐姿',
    rootYOffset: -3.65,
    showSeat: true,
    bones: {
      '腰': [-0.08, 0, 0],
      '上半身': [0.06, 0, 0],
      '左腕': [-0.18, 0, -0.16],
      '左ひじ': [-0.42, 0, 0.18],
      '右腕': [-0.18, 0, 0.16],
      '右ひじ': [-0.42, 0, -0.18],
      '左足': [-1.42, 0.08, 0.06],
      '左ひざ': [1.46, 0, 0],
      '左足首': [-0.06, 0, 0],
      '右足': [-1.42, -0.08, -0.06],
      '右ひざ': [1.46, 0, 0],
      '右足首': [-0.06, 0, 0],
    },
  },
  kneel_seiza: {
    key: 'kneel_seiza',
    label: '日式正坐 / 跪姿',
    rootYOffset: -4.55,
    showSeat: false,
    bones: {
      '腰': [-0.04, 0, 0],
      '上半身': [-0.03, 0, 0],
      '左腕': [-0.22, 0, -0.12],
      '左ひじ': [-0.52, 0, 0.28],
      '右腕': [-0.22, 0, 0.12],
      '右ひじ': [-0.52, 0, -0.28],
      '左足': [-1.18, 0.06, 0.04],
      '左ひざ': [2.42, 0, 0],
      '左足首': [0.55, 0, 0],
      '右足': [-1.18, -0.06, -0.04],
      '右ひざ': [2.42, 0, 0],
      '右足首': [0.55, 0, 0],
    },
  },
  lying: {
    key: 'lying',
    label: '卧姿 / 躺卧',
    rootYOffset: -7.9,
    rootRx: -1.46,
    showSeat: false,
    bones: {
      '上半身': [0.12, 0, 0],
      '首': [0.22, 0, 0],
      '左腕': [-0.12, 0, -0.35],
      '左ひじ': [-0.38, 0, 0.15],
      '右腕': [-0.12, 0, 0.35],
      '右ひじ': [-0.38, 0, -0.15],
      '左足': [-0.16, 0, 0.08],
      '左ひざ': [0.32, 0, 0],
      '右足': [-0.08, 0, -0.08],
      '右ひざ': [0.18, 0, 0],
    },
  },
  dynamic_leap: {
    key: 'dynamic_leap',
    label: '跃动腾空',
    rootYOffset: 1.55,
    showSeat: false,
    bones: {
      '腰': [0.14, -0.18, 0.08],
      '上半身': [-0.16, 0.20, -0.08],
      '左腕': [-0.72, -0.20, -0.58],
      '左ひじ': [-0.45, 0, 0],
      '右腕': [0.46, 0.18, 0.52],
      '右ひじ': [-0.58, 0, 0],
      '左足': [-0.68, 0, 0.10],
      '左ひざ': [1.18, 0, 0],
      '右足': [0.36, 0, -0.08],
      '右ひざ': [0.42, 0, 0],
    },
  },
});

export function resolvePoseFromText(rawText) {
  const t = ' ' + splitCleanTags(rawText).map(normTagKey).join(' , ') + ' ';
  const rawZh = String(rawText || '');
  if (hasAny(t, [' lying ', ' on back ', ' on stomach ', ' on side ', ' fetal position ']) || /躺|卧姿|趴/.test(rawZh)) {
    return POSE_PRESETS.lying;
  }
  if (hasAny(t, [' seiza ', ' kneeling ', ' one knee ', ' all fours ']) || /正坐|跪/.test(rawZh)) {
    return POSE_PRESETS.kneel_seiza;
  }
  if (hasAny(t, [' sitting ', ' crossed legs ', ' butterfly sitting ', ' indian style ', ' lotus position ', ' hugging own legs ', ' straddling ']) || /坐姿|盘腿|坐着/.test(rawZh)) {
    return POSE_PRESETS.sitting;
  }
  if (hasAny(t, [' jumping ', ' floating ', ' running ', ' flying ', ' fighting stance ', ' kicking ']) || /跃|跳跃|奔跑|腾空/.test(rawZh)) {
    return POSE_PRESETS.dynamic_leap;
  }
  if (hasAny(t, [' arms crossed ', ' folded arms ']) || /抱臂|抱胸/.test(rawZh)) {
    return POSE_PRESETS.arms_crossed;
  }
  if (hasAny(t, [' hand on hip ', ' hands on hips ']) || /叉腰/.test(rawZh)) {
    return POSE_PRESETS.hands_on_hips;
  }
  if (hasAny(t, [' peace sign ', ' v ', ' waving ', ' reaching ', ' pointing ', ' salute ']) || /比耶|挥手|伸手/.test(rawZh)) {
    return POSE_PRESETS.reach_v;
  }
  if (hasAny(t, [' looking back ', ' over shoulder ']) || /回眸|回头/.test(rawZh)) {
    return POSE_PRESETS.looking_back;
  }
  if (hasAny(t, [' arms away from body ', ' spread arms ', ' character sheet ', ' reference sheet ']) || /立绘|双臂微离/.test(rawZh)) {
    return POSE_PRESETS.stand_sheet;
  }
  return POSE_PRESETS.stand_neutral;
}

/**
 * 移植自 vmd_studio gaze_brick_service：解剖学三段舒适锥动态眼神追焦。
 * 输入相机方位/俯仰与角色躯干朝向（度），返回颈/头局部增量旋转弧度 [rx, ry, rz]。
 */
export function solveHeadGazeAngles(camYawDeg, camPitchDeg, actorYawDeg = 0, opts = {}) {
  if (opts.gazeAway) {
    return { mode: 'away', neck: [0.06, -0.28, 0], head: [0.08, -0.34, 0], showCone: false };
  }
  let deltaYaw = normYaw((Number(camYawDeg) || 0) - (Number(actorYawDeg) || 0));
  const absDelta = Math.abs(deltaYaw);
  const pitchRad = clamp(-(Number(camPitchDeg) || 0) * (Math.PI / 180) * 0.58, -0.42, 0.42);

  // |Δψ| <= 98°：正面直视舒适锥（颈分担 38%，头分担 62%，总偏航钳位 ±52°）
  if (absDelta <= 98) {
    const clampedYaw = clamp(deltaYaw, -52, 52) * (Math.PI / 180);
    return {
      mode: 'direct_gaze',
      neck: [pitchRad * 0.38, clampedYaw * 0.38, 0],
      head: [pitchRad * 0.62, clampedYaw * 0.62, 0],
      showCone: true,
    };
  }
  // 98° < |Δψ| <= 156° 且允许回眸：越肩回眸（颈头极限柔和回望 ±64°）
  if (absDelta <= 156 && opts.preferLookBack) {
    const sign = deltaYaw >= 0 ? 1 : -1;
    const clampedYaw = sign * 64 * (Math.PI / 180);
    return {
      mode: 'over_shoulder',
      neck: [pitchRad * 0.35, clampedYaw * 0.42, -sign * 0.05],
      head: [pitchRad * 0.55, clampedYaw * 0.58, -sign * 0.06],
      showCone: true,
    };
  }
  // > 156° 纯背影保护：零强扭猫头鹰脖子
  return { mode: 'back_silhouette', neck: [0, 0, 0], head: [0, 0, 0], showCone: false };
}

const COLOR_RULES = [
  { hex: '#f1f5f9', re: /\b(?:silver|white|platinum|grey|gray)\b|银|白|灰/i },
  { hex: '#facc15', re: /\b(?:blonde|yellow|golden|flaxen)\b|金|亚麻|黄/i },
  { hex: '#1e293b', re: /\b(?:black|dark|raven)\b|黑|墨/i },
  { hex: '#f472b6', re: /\b(?:pink|rose|peach|cherry)\b|粉|樱/i },
  { hex: '#ef4444', re: /\b(?:red|crimson|scarlet|burgundy|maroon)\b|红|绯|酒红/i },
  { hex: '#38bdf8', re: /\b(?:blue|aqua|cyan|teal|azure|navy)\b|蓝|青|水色|海军蓝/i },
  { hex: '#a855f7', re: /\b(?:purple|violet|lavender|lilac)\b|紫|薰衣草/i },
  { hex: '#34d399', re: /\b(?:green|mint|emerald|olive)\b|绿|薄荷|翠/i },
  { hex: '#fb923c', re: /\b(?:orange|amber|coral)\b|橙|橘|琥珀/i },
  { hex: '#854d0e', re: /\b(?:brown|chestnut|brunette|coffee)\b|棕|茶|栗/i },
];

function matchColorHex(rawText, fallbackHex) {
  const s = String(rawText || '');
  if (!s.trim()) return fallbackHex;
  for (const r of COLOR_RULES) {
    if (r.re.test(s)) return r.hex;
  }
  return fallbackHex;
}

/** 解析单个角色的 L2 全息几何特征（发长/发色/裙装/体态/挂件）。 */
export function resolveActorFeatures(person, facets = {}) {
  const slots = person?.slots || {};
  const gender = person?.gender || 'female';
  const hairText = [slotActiveText(slots.hair), person?.extra || ''].join(', ').toLowerCase();
  const outfitText = [slotActiveText(slots.outfit), person?.extra || ''].join(', ').toLowerCase();
  const gearText = [slotActiveText(slots.gear), slotActiveText(slots.outfit), person?.extra || ''].join(', ').toLowerCase();
  const faceText = [slotActiveText(slots.face), slotActiveText(slots.action), person?.extra || ''].join(', ').toLowerCase();

  const facetFlat = Object.values(facets || {}).flat().join(' ');

  // 发型几何类目
  let hairStyle = 'medium';
  if (/twintails|twin tails|双马尾/.test(hairText)) hairStyle = 'twintails';
  else if (/ponytail|high ponytail|side ponytail|马尾|束发/.test(hairText) || facetFlat.includes('tie-up')) hairStyle = 'ponytail';
  else if (/very long hair|long hair|hime cut|长发|长直发/.test(hairText) || facetFlat.includes('len-long')) hairStyle = 'long';
  else if (/short hair|bob cut|pixie|短发/.test(hairText) || facetFlat.includes('len-short')) hairStyle = 'short';

  // 穿搭体量类目
  let outfitShape = 'casual';
  if (/dress|gown|skirt|maid|kimono|lolita|礼服|连衣裙|百褶裙|裙|女仆|和服/.test(outfitText) || facetFlat.includes('ty-dress')) {
    outfitShape = 'gown_skirt';
  } else if (/bikini|swimsuit|bodysuit|leotard|泳装|比基尼|紧身|连体/.test(outfitText) || /ty-swim|ty-body/.test(facetFlat)) {
    outfitShape = 'swim_bodysuit';
  } else if (/suit|blazer|jacket|coat|uniform|cape|cloak|西装|夹克|外套|大衣|制服|披风/.test(outfitText)) {
    outfitShape = 'coat_blazer';
  }

  return {
    gender,
    bodyScale: gender === 'male'
      ? { shoulderX: 1.18, hipX: 0.92, heightY: 1.06 }
      : (gender === 'other' ? { shoulderX: 1.05, hipX: 0.98, heightY: 1.02 } : { shoulderX: 1.0, hipX: 1.0, heightY: 1.0 }),
    hairStyle,
    hairHex: matchColorHex(hairText, '#38bdf8'),
    outfitShape,
    clothHex: matchColorHex(outfitText, gender === 'male' ? '#3b82f6' : '#4a7fd0'),
    gazeAway: /looking away|closed eyes|sleeping|eye mask|移开视线|闭眼/.test(faceText),
    props: {
      glasses: /glasses|eyewear|sunglasses|monocle|眼镜|墨镜/.test(gearText),
      wings: /\bwings\b|angel wings|demon wings|羽翼|翅膀/.test(gearText),
      tail: /\btail\b|cat tail|fox tail|demon tail|尾巴/.test(gearText),
      handheld: /sword|katana|weapon|staff|wand|gun|rifle|umbrella|parasol|camera|microphone|剑|刀|法杖|枪|伞|相机|麦克风/.test(gearText),
    },
  };
}

// 基于 vmd_studio STAGE_LIGHT_PROFILES 扩展的 6 档摄影棚色温预设
export const LIGHT_MOOD_PROFILES = Object.freeze({
  studio_default: {
    key: 'studio_default', label: '标准蓝灰影棚',
    bgHex: '#111722', backdropTop: '#1e293b', backdropBot: '#0f172a',
    hemiSky: 0xbcd4ff, hemiGround: 0x2a2018, hemiIntensity: 0.88,
    keyColor: 0xffffff, keyIntensity: 1.45,
    fillColor: 0xcfe0ff, fillIntensity: 0.42,
    rimColor: 0x60a5fa, rimIntensity: 0.68,
    gridMain: 0x3b5270, gridSub: 0x243449,
  },
  sunset_warm: {
    key: 'sunset_warm', label: '夕阳琥珀暖光',
    bgHex: '#1c1417', backdropTop: '#7c2d12', backdropBot: '#1f1624',
    hemiSky: 0xfdba74, hemiGround: 0x3b1d1a, hemiIntensity: 0.82,
    keyColor: 0xffedd5, keyIntensity: 1.65,
    fillColor: 0xfb923c, fillIntensity: 0.36,
    rimColor: 0xfbbf24, rimIntensity: 1.15,
    gridMain: 0x78432b, gridSub: 0x3d241c,
  },
  cyber_neon: {
    key: 'cyber_neon', label: '暗夜赛博霓虹',
    bgHex: '#0d0d1a', backdropTop: '#311042', backdropBot: '#09192b',
    hemiSky: 0x818cf8, hemiGround: 0x1e1b4b, hemiIntensity: 0.72,
    keyColor: 0xe0e7ff, keyIntensity: 1.25,
    fillColor: 0x22d3ee, fillIntensity: 0.58,
    rimColor: 0xf43f5e, rimIntensity: 1.35,
    gridMain: 0x4f46e5, gridSub: 0x1e293b,
  },
  dramatic_rim: {
    key: 'dramatic_rim', label: '强逆光暗调',
    bgHex: '#0a0d12', backdropTop: '#1f2937', backdropBot: '#090b10',
    hemiSky: 0x94a3b8, hemiGround: 0x0f172a, hemiIntensity: 0.45,
    keyColor: 0xf8fafc, keyIntensity: 0.92,
    fillColor: 0x475569, fillIntensity: 0.22,
    rimColor: 0xfef08a, rimIntensity: 1.95,
    gridMain: 0x334155, gridSub: 0x1e293b,
  },
  daylight_clear: {
    key: 'daylight_clear', label: '清透自然日光',
    bgHex: '#131d29', backdropTop: '#1d4ed8', backdropBot: '#1e293b',
    hemiSky: 0xe0f2fe, hemiGround: 0x334155, hemiIntensity: 1.02,
    keyColor: 0xffffff, keyIntensity: 1.52,
    fillColor: 0xbae6fd, fillIntensity: 0.52,
    rimColor: 0x7dd3fc, rimIntensity: 0.65,
    gridMain: 0x38bdf8, gridSub: 0x1e3a5f,
  },
  pure_isolated: {
    key: 'pure_isolated', label: '纯净隔离底',
    bgHex: '#181c23', backdropTop: '#334155', backdropBot: '#1e293b',
    hemiSky: 0xffffff, hemiGround: 0x64748b, hemiIntensity: 0.95,
    keyColor: 0xffffff, keyIntensity: 1.50,
    fillColor: 0xe2e8f0, fillIntensity: 0.50,
    rimColor: 0x94a3b8, rimIntensity: 0.55,
    gridMain: 0x475569, gridSub: 0x2d3748,
  },
});

export function resolveLightMood(sceneText, isEmptyScene = false) {
  if (isEmptyScene) return LIGHT_MOOD_PROFILES.pure_isolated;
  const low = String(sceneText || '').toLowerCase();
  if (/simple background|white background|grey background|纯白|白底|灰底|隔离/.test(low)) {
    return LIGHT_MOOD_PROFILES.pure_isolated;
  }
  if (/sunset|dusk|twilight|golden hour|warm|fireplace|candle|夕阳|黄昏|暖光|烛光/.test(low)) {
    return LIGHT_MOOD_PROFILES.sunset_warm;
  }
  if (/neon|cyberpunk|night|club|rain|starry|moonlight|霓虹|赛博|夜景|雨夜|星空|月光/.test(low)) {
    return LIGHT_MOOD_PROFILES.cyber_neon;
  }
  if (/backlighting|chiaroscuro|tenebrism|spotlight|rim light|dark|shadow|逆光|明暗|暗调|聚光灯/.test(low)) {
    return LIGHT_MOOD_PROFILES.dramatic_rim;
  }
  if (/\b(?:sky|beach|ocean|sea|park|garden|classroom|sunlight|day|daylight|daytime)\b|晴|海边|沙滩|教室|花园|阳光/.test(low)) {
    return LIGHT_MOOD_PROFILES.daylight_clear;
  }
  return LIGHT_MOOD_PROFILES.studio_default;
}

/** 计算多人防碰撞舞台编队坐标（复用 vmd_studio ENSEMBLE_FORMATION_RULES 错位防叠原则）。 */
export function computeActorFormation(count, allText = '') {
  const n = Math.max(0, Number(count) || 0);
  if (n === 0) return [];
  if (n === 1) return [{ x: 0, z: 0, bodyYawDeg: 0 }];
  const low = String(allText || '').toLowerCase();
  if (n === 2) {
    if (/back-to-back|背靠背/.test(low)) {
      return [
        { x: -2.6, z: 0.4, bodyYawDeg: -68 },
        { x: 2.6, z: -0.4, bodyYawDeg: 112 },
      ];
    }
    if (/facing another|eye contact|holding hands|对视|面对面|牵手/.test(low)) {
      return [
        { x: -3.6, z: 0.8, bodyYawDeg: 36 },
        { x: 3.6, z: -0.4, bodyYawDeg: -36 },
      ];
    }
    return [
      { x: -3.5, z: 1.4, bodyYawDeg: 10 },
      { x: 3.9, z: -2.0, bodyYawDeg: -16 },
    ];
  }
  const out = [];
  const span = Math.min(14, 4.2 * (n - 1));
  for (let i = 0; i < n; i += 1) {
    const u = n === 1 ? 0 : (i / (n - 1)) * 2 - 1;
    out.push({
      x: Math.round(u * span * 50) / 100,
      z: Math.round((i === 0 ? 1.5 : -Math.abs(u) * 3.2) * 100) / 100,
      bodyYawDeg: Math.round(-u * 18),
    });
  }
  return out;
}

/**
 * 核心总控：将装配台状态（或悬停预览的抽卡结果）编译为完整的 3D 舞台规格 StageSpec。
 */
export function compileWorkspaceToStageSpec(assembly, opts = {}) {
  const a = assembly || { scene: {}, people: [] };
  const scene = a.scene || {};
  const people = Array.isArray(a.people) ? a.people : [];
  const profilePos = String(opts.profilePositive || '');
  const facets = opts.facets || {};

  const sceneTexts = [
    slotActiveText(scene.composition),
    slotActiveText(scene.background),
    slotActiveText(scene.style),
    slotActiveText(scene.artist),
    scene.extra || '',
  ].filter(Boolean);

  const peopleTexts = people.map((p) => [
    slotActiveText(p?.slots?.role),
    slotActiveText(p?.slots?.hair),
    slotActiveText(p?.slots?.face),
    slotActiveText(p?.slots?.outfit),
    slotActiveText(p?.slots?.gear),
    slotActiveText(p?.slots?.action),
    p?.extra || '',
  ].filter(Boolean).join(', '));

  const asmCombinedText = [...sceneTexts, ...peopleTexts].join(', ');
  const nonCompTexts = [
    slotActiveText(scene.background),
    slotActiveText(scene.style),
    slotActiveText(scene.artist),
    scene.extra || '',
    ...peopleTexts,
  ].filter(Boolean).join(', ');
  const presetSig = extractCameraSignalsFromText(profilePos);
  const asmSig = extractCameraSignalsFromText(asmCombinedText);
  const extraCamSig = extractCameraSignalsFromText(nonCompTexts);
  const hasExtraCamOverride = extraCamSig.yawDeg !== null || extraCamSig.pitchDeg !== null
    || extraCamSig.dist !== null || extraCamSig.fov !== null || extraCamSig.rollDeg !== null;

  // 1. 合成目标相机姿态：
  // 若当前构图槽正处于 3D 手动调镜锁入态（_tagSig 一致且其他意群未额外指定新机位），
  // 100% 忠实保留手动五维浮点姿态（防左右负角镜像翻转、防预设前缀劫持平视归零维度）。
  const compSig = scene.composition?.mode === 'locked'
    ? String(scene.composition.free || scene.composition.tags || scene.composition.pick || '').trim()
    : '';
  const pinnedCam = (a.stageCam && typeof a.stageCam._tagSig === 'string'
    && compSig && a.stageCam._tagSig === compSig && !hasExtraCamOverride)
    ? a.stageCam
    : null;

  const baseCam = opts.fallbackCamera ? normalizeCamera(opts.fallbackCamera) : DEFAULT_CAMERA;
  let targetCamera;
  if (pinnedCam) {
    targetCamera = normalizeCamera(pinnedCam);
  } else {
    targetCamera = normalizeCamera({
      yawDeg: asmSig.yawDeg ?? presetSig.yawDeg ?? baseCam.yawDeg,
      pitchDeg: asmSig.pitchDeg ?? presetSig.pitchDeg ?? baseCam.pitchDeg,
      dist: asmSig.dist ?? presetSig.dist ?? baseCam.dist,
      fov: asmSig.fov ?? presetSig.fov ?? baseCam.fov,
      rollDeg: asmSig.rollDeg ?? presetSig.rollDeg ?? baseCam.rollDeg,
    });
    // 多人自动退远视距包络（对齐 vmd_studio 契约 24：只拉远 dist 不篡改旋转角）
    if (people.length >= 2 && asmSig.dist === null) {
      targetCamera.dist = clamp(targetCamera.dist * (1 + Math.min(0.45, (people.length - 1) * 0.22)), 24, 88);
    }
  }

  // 2. L1 空间冲突雷达检测（同时识别词条显式景别与手动锁定镜头的实时景别）
  const effAsmFraming = asmSig.framingKey || (pinnedCam ? resolveFramingByDist(targetCamera.dist).key : null);
  const conflicts = [];
  if (presetSig.framingKey && effAsmFraming && presetSig.framingKey !== effAsmFraming) {
    const narrowSet = new Set(['closeup', 'upper']);
    const wideSet = new Set(['full', 'wide', 'cowboy']);
    if ((narrowSet.has(presetSig.framingKey) && (wideSet.has(effAsmFraming) || asmSig.footFocus))
      || (wideSet.has(presetSig.framingKey) && presetSig.framingKey === 'full' && effAsmFraming === 'closeup')) {
      conflicts.push({
        code: 'framing_clash',
        title: '预设与槽位景别冲突',
        message: `参数预设含「${presetSig.framingKey}」固定约束，与当前装配「${effAsmFraming}」裁切范围打架`,
      });
    }
  } else if ((presetSig.framingKey === 'closeup' || presetSig.framingKey === 'upper') && asmSig.footFocus) {
    conflicts.push({
      code: 'foot_crop_clash',
      title: '焦点部位被取景框裁切',
      message: '参数预设锁死了上半身/特写，但词条包含腿足部焦点，成图易发生构图撕裂',
    });
  }

  const presetLow = ' ' + splitCleanTags(profilePos).map(normTagKey).join(' , ') + ' ';
  if (presetLow.includes(' solo ') && people.length !== 1) {
    conflicts.push({
      code: 'count_clash',
      title: '预设 solo 与人数冲突',
      message: `参数预设固定含 solo（单人），但当前舞台有 ${people.length} 人`,
    });
  }

  const asmLow = ' ' + splitCleanTags(asmCombinedText).map(normTagKey).join(' , ') + ' ';
  if (asmLow.includes(' from above ') && asmLow.includes(' from below ')) {
    conflicts.push({
      code: 'elevation_clash',
      title: '俯仰视角互斥',
      message: '当前词条同时包含 from above（俯拍）与 from below（仰拍）',
    });
  }

  // 3. 角色编队、骨骼母姿态与眼神追焦
  const formation = computeActorFormation(people.length, asmCombinedText);
  const actors = people.map((p, idx) => {
    const pText = peopleTexts[idx] || '';
    const pose = resolvePoseFromText([pText, slotActiveText(scene.composition), scene.extra || ''].join(', '));
    const features = resolveActorFeatures(p, facets);
    const slotPos = formation[idx] || { x: 0, z: 0, bodyYawDeg: 0 };
    const preferLookBack = pose.key === 'looking_back' || asmSig.lookingBack || /looking at viewer|直视/.test(pText.toLowerCase());
    const gaze = solveHeadGazeAngles(targetCamera.yawDeg, targetCamera.pitchDeg, slotPos.bodyYawDeg, {
      gazeAway: features.gazeAway,
      preferLookBack,
    });
    return {
      uid: p.uid || (idx + 1),
      idx,
      label: `P${idx + 1}`,
      position: slotPos,
      pose,
      gaze,
      features,
    };
  });

  // 4. 光影与背景画板氛围
  const bgAndLightText = [
    slotActiveText(scene.background),
    slotActiveText(scene.style),
    slotActiveText(scene.composition),
    scene.extra || '',
  ].join(', ');
  const isEmptyScene = !bgAndLightText.trim();
  const lightMood = resolveLightMood(bgAndLightText, isEmptyScene);

  const camTags = cameraToCompositionTags(targetCamera, {
    keepLookingBack: asmSig.lookingBack || actors.some((ac) => ac.pose.key === 'looking_back'),
  });

  return {
    camera: targetCamera,
    camTags,
    hasExplicitAsmCam: asmSig.yawDeg !== null || asmSig.pitchDeg !== null || asmSig.dist !== null || asmSig.fov !== null || asmSig.rollDeg !== null,
    conflicts,
    actors,
    noHumans: people.length === 0,
    bgTail: opts.bgTail !== false,
    lightMood,
  };
}

/** 将单张抽卡结果的 detail 数组转换为临时虚拟 assembly，供悬停/点选卡片时在 3D 舞台实时透视其空间构图。 */
export function drawDetailToStageAssembly(detail) {
  const rows = Array.isArray(detail) ? detail : [];
  const scene = {
    background: { kind: '背景', mode: 'off', pick: '', tags: '' },
    style: { kind: '风格', mode: 'off', pick: '', tags: '' },
    artist: { kind: '画师', mode: 'off', pick: '', tags: '' },
    composition: { kind: '构图', mode: 'off', pick: '', tags: '' },
    extra: '',
  };
  const peopleMap = new Map();
  const ensurePerson = (idx) => {
    if (!peopleMap.has(idx)) {
      peopleMap.set(idx, {
        uid: idx + 1,
        gender: 'female',
        slots: {
          role: { kind: '角色', mode: 'off', pick: '', tags: '' },
          hair: { kind: '发型', mode: 'off', pick: '', tags: '' },
          face: { kind: '表情', mode: 'off', pick: '', tags: '' },
          outfit: { kind: '服装', mode: 'off', pick: '', tags: '' },
          gear: { kind: '物品', mode: 'off', pick: '', tags: '' },
          action: { kind: '动作', mode: 'off', pick: '', tags: '' },
        },
        extra: '',
      });
    }
    return peopleMap.get(idx);
  };

  let sawNoHumans = false;
  for (const r of rows) {
    if (!r || r.empty || r.skipped) continue;
    const rawTags = r.tags;
    const tagStr = Array.isArray(rawTags) ? rawTags.join(', ') : String(rawTags || '');
    if (!tagStr.trim()) continue;
    const low = tagStr.toLowerCase();
    if (r.slot === 'count_tags') {
      if (low.includes('no humans')) sawNoHumans = true;
      if (/\b2boys\b/.test(low)) {
        ensurePerson(0).gender = 'male';
        ensurePerson(1).gender = 'male';
      } else if (/\b2girls\b/.test(low)) {
        ensurePerson(0).gender = 'female';
        ensurePerson(1).gender = 'female';
      } else if (/1boy\s*,\s*1girl/.test(low)) {
        ensurePerson(0).gender = 'male';
        ensurePerson(1).gender = 'female';
      } else if (/1girl\s*,\s*1boy/.test(low)) {
        ensurePerson(0).gender = 'female';
        ensurePerson(1).gender = 'male';
      } else if (!sawNoHumans) {
        const p1 = ensurePerson(0);
        if (/\b\d*boys?\b/.test(low) && !/\b\d*girls?\b/.test(low)) p1.gender = 'male';
      }
      continue;
    }
    if (['fixed_head', 'fixed_tail', 'positive', 'negative', 'template'].includes(r.slot)) continue;
    const g = String(r.group || '');
    const pMatch = g.match(/^P(\d+)$/i);
    const pIdx = pMatch ? Math.max(0, Number(pMatch[1]) - 1) : 0;
    const k = String(r.kind || r.friendly || r.pool || r.slot || '');

    if (/背景/.test(k)) scene.background = { kind: '背景', mode: 'locked', pick: r.pick || tagStr, tags: tagStr };
    else if (/画师/.test(k)) scene.artist = { kind: '画师', mode: 'locked', pick: r.pick || tagStr, tags: tagStr };
    else if (/构图/.test(k)) scene.composition = { kind: '构图', mode: 'locked', pick: r.pick || tagStr, tags: tagStr };
    else if (/风格/.test(k)) scene.style = { kind: '风格', mode: 'locked', pick: r.pick || tagStr, tags: tagStr };
    else if (g === '场景') {
      scene.extra = [scene.extra, tagStr].filter(Boolean).join(', ');
    } else {
      const p = ensurePerson(pIdx);
      if (/角色/.test(k)) p.slots.role = { kind: '角色', mode: 'locked', pick: r.pick || tagStr, tags: tagStr };
      else if (/发型/.test(k)) p.slots.hair = { kind: '发型', mode: 'locked', pick: r.pick || tagStr, tags: tagStr };
      else if (/表情/.test(k)) p.slots.face = { kind: '表情', mode: 'locked', pick: r.pick || tagStr, tags: tagStr };
      else if (/服装|衣着/.test(k)) p.slots.outfit = { kind: '服装', mode: 'locked', pick: r.pick || tagStr, tags: tagStr };
      else if (/动作/.test(k)) p.slots.action = { kind: '动作', mode: 'locked', pick: r.pick || tagStr, tags: tagStr };
      else if (/物品|身体|配饰|装备/.test(k)) p.slots.gear = { kind: '物品', mode: 'locked', pick: r.pick || tagStr, tags: tagStr };
      else p.extra = [p.extra, tagStr].filter(Boolean).join(', ');
    }
  }
  if (!sawNoHumans && peopleMap.size === 0) ensurePerson(0);
  const people = sawNoHumans ? [] : [...peopleMap.entries()].sort((a, b) => a[0] - b[0]).map(([, v]) => v);
  return { scene, people };
}
