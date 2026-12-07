// 27 骨动漫比例立体关节素体与 L2 全息外观特征层。
//
// 骨骼坐标体系传承自 vmd_studio_repo/frontend/public/lib/rig.js（g2f 标准人形比例，高约 17.5 单位，
// 角色正面朝向 Three.js 世界 -Z 或经根节点调朝向；为直观对齐轨道相机球坐标，本舞台约定角色默认正面朝 +Z，
// 即相机在 yaw=0°, z>0 时正视角色面部）。

const G2F_BONES = [
  ['全ての親', null, [0, 0, 0]],
  ['センター', '全ての親', [0, 8.99, 0]],
  ['グルーブ', 'センター', [0, 8.99, 0]],
  ['腰', 'グルーブ', [0, 10.59, -0.03]],
  ['下半身', '腰', [0, 10.77, 0.15]],
  ['上半身', '腰', [0, 10.47, -0.18]],
  ['上半身2', '上半身', [0, 11.44, -0.08]],
  ['首', '上半身2', [0, 15.36, -0.32]],
  ['頭', '首', [0, 16.22, -0.16]],

  ['左肩', '上半身2', [0.18, 14.71, 0]],
  ['左腕', '左肩', [1.42, 14.68, -0.35]],
  ['左ひじ', '左腕', [3.72, 12.86, -0.34]],
  ['左手首', '左ひじ', [5.61, 11.50, -0.26]],

  ['右肩', '上半身2', [-0.18, 14.71, 0]],
  ['右腕', '右肩', [-1.42, 14.68, -0.35]],
  ['右ひじ', '右腕', [-3.72, 12.86, -0.34]],
  ['右手首', '右ひじ', [-5.61, 11.50, -0.26]],

  ['左足', '下半身', [0.86, 9.80, 0.01]],
  ['左ひざ', '左足', [0.99, 5.35, 0.08]],
  ['左足首', '左ひざ', [1.07, 0.65, -0.20]],
  ['左つま先', '左足首', [1.20, 0.17, 0.88]],

  ['右足', '下半身', [-0.86, 9.80, 0.01]],
  ['右ひざ', '右足', [-0.99, 5.35, 0.08]],
  ['右足首', '右ひざ', [-1.07, 0.65, -0.20]],
  ['右つま先', '右足首', [-1.20, 0.17, 0.88]],
];

function makeLimbSegment(THREE, from, to, radius, mat) {
  const dir = new THREE.Vector3().subVectors(to, from);
  const len = dir.length();
  const geo = new THREE.CapsuleGeometry(radius, Math.max(0.02, len - radius * 2), 6, 14);
  const mesh = new THREE.Mesh(geo, mat);
  mesh.position.copy(from).addScaledVector(dir, 0.5);
  if (len > 1e-5) {
    mesh.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), dir.clone().normalize());
  }
  mesh.castShadow = true;
  mesh.receiveShadow = true;
  return mesh;
}

/**
 * 构建单个全息关节角色实例，附带：
 *   - 6 个骨骼空间锚点（供左右停靠轨 45° 折线引线实时投影追踪）
 *   - L2 发型几何层（短发 / 中发 / 披肩长发 / 马尾 / 双马尾）
 *   - L2 服饰体量全息线框层（百褶礼服伞裙 / 挺括外套廓形 / 紧身流线）
 *   - L2 挂件与眼神视线锥（眼镜 / 羽翼 / 尾巴 / 手持长柄 / 坐姿方墩 / 面部视线锥）
 */
export function createStageActor(THREE) {
  const absPos = {};
  for (const [name, , coords] of G2F_BONES) {
    absPos[name] = new THREE.Vector3(coords[0], coords[1], coords[2]);
  }

  const matSkin = new THREE.MeshStandardMaterial({
    color: 0xdbeafe,
    roughness: 0.52,
    metalness: 0.08,
    transparent: true,
    opacity: 0.92,
  });
  const matCloth = new THREE.MeshStandardMaterial({
    color: 0x4a7fd0,
    roughness: 0.44,
    metalness: 0.12,
    transparent: true,
    opacity: 0.90,
  });
  const matClothSub = new THREE.MeshStandardMaterial({
    color: 0x2c5282,
    roughness: 0.48,
    metalness: 0.10,
    transparent: true,
    opacity: 0.90,
  });
  const matHair = new THREE.MeshStandardMaterial({
    color: 0x38bdf8,
    roughness: 0.42,
    metalness: 0.14,
    transparent: true,
    opacity: 0.88,
  });
  const matHoloWire = new THREE.LineBasicMaterial({
    color: 0x7dd3fc,
    transparent: true,
    opacity: 0.62,
  });
  const matHoloFill = new THREE.MeshStandardMaterial({
    color: 0x38bdf8,
    roughness: 0.35,
    metalness: 0.15,
    transparent: true,
    opacity: 0.28,
    side: THREE.DoubleSide,
  });
  const matEye = new THREE.MeshBasicMaterial({ color: 0x0f172a });

  const root = new THREE.Group();
  root.name = 'HolorigActor';

  const bones = {};
  for (const [name, parent] of G2F_BONES) {
    const g = new THREE.Group();
    g.name = name;
    const pAbs = parent ? absPos[parent] : new THREE.Vector3(0, 0, 0);
    g.position.copy(absPos[name]).sub(pAbs);
    g.userData.restPos = g.position.clone();
    g.userData.targetQuat = new THREE.Quaternion();
    if (parent && bones[parent]) bones[parent].add(g);
    else root.add(g);
    bones[name] = g;
  }

  const V = (x, y, z) => new THREE.Vector3(x, y, z);

  // ---- 躯干与胸胯 ----
  const pelvis = new THREE.Mesh(new THREE.CylinderGeometry(1.22, 1.08, 1.72, 18), matClothSub);
  pelvis.position.set(0, -0.28, 0.02);
  pelvis.scale.z = 0.76;
  pelvis.castShadow = true;
  bones['腰'].add(pelvis);

  bones['上半身'].add(
    makeLimbSegment(THREE, V(0, 0, 0), new THREE.Vector3().subVectors(absPos['上半身2'], absPos['上半身']), 1.18, matCloth),
  );

  const chest = new THREE.Mesh(new THREE.CylinderGeometry(1.30, 1.48, 3.82, 20), matCloth);
  chest.position.set(0, 1.92, -0.02);
  chest.scale.z = 0.72;
  chest.castShadow = true;
  bones['上半身2'].add(chest);

  const shoulderCap = new THREE.Mesh(new THREE.SphereGeometry(1.32, 16, 12), matCloth);
  shoulderCap.position.set(0, 3.62, -0.02);
  shoulderCap.scale.set(1.02, 0.48, 0.72);
  shoulderCap.castShadow = true;
  bones['上半身2'].add(shoulderCap);

  // ---- 颈部与头部（角色面部朝 +Z） ----
  bones['首'].add(
    makeLimbSegment(THREE, V(0, 0, 0), new THREE.Vector3().subVectors(absPos['頭'], absPos['首']), 0.38, matSkin),
  );

  const head = new THREE.Mesh(new THREE.SphereGeometry(1.24, 24, 20), matSkin);
  head.position.set(0, 0.74, -0.02);
  head.scale.set(0.92, 1.05, 0.95);
  head.castShadow = true;
  bones['頭'].add(head);

  // 鼻尖与双眼（标定正前方向 +Z，旋转时朝向一目了然）
  const nose = new THREE.Mesh(new THREE.ConeGeometry(0.16, 0.36, 10), matSkin);
  nose.position.set(0, 0.58, 1.18);
  nose.rotation.x = Math.PI / 2;
  bones['頭'].add(nose);

  const eyeGeo = new THREE.SphereGeometry(0.14, 12, 10);
  for (const ex of [-0.42, 0.42]) {
    const eye = new THREE.Mesh(eyeGeo, matEye);
    eye.position.set(ex, 0.86, 1.08);
    eye.scale.set(1, 1.32, 0.52);
    bones['頭'].add(eye);
  }

  // 面部视线锥（L2 动态眼神追焦指示器）
  const gazeGeo = new THREE.ConeGeometry(0.52, 2.8, 16, 1, true);
  gazeGeo.translate(0, -1.4, 0);
  gazeGeo.rotateX(-Math.PI / 2);
  const gazeMat = new THREE.MeshBasicMaterial({
    color: 0x38bdf8,
    transparent: true,
    opacity: 0.16,
    side: THREE.DoubleSide,
    depthWrite: false,
  });
  const gazeCone = new THREE.Mesh(gazeGeo, gazeMat);
  gazeCone.position.set(0, 0.84, 1.15);
  bones['頭'].add(gazeCone);

  // ---- L2 发型几何特征组 ----
  const hairCap = new THREE.Mesh(new THREE.SphereGeometry(1.29, 24, 18), matHair);
  hairCap.position.set(0, 0.86, -0.26);
  hairCap.scale.set(0.98, 1.02, 1.02);
  bones['頭'].add(hairCap);

  const hairMedium = new THREE.Mesh(new THREE.CapsuleGeometry(0.66, 1.45, 5, 12), matHair);
  hairMedium.position.set(0, -0.18, -0.58);
  bones['頭'].add(hairMedium);

  const hairShort = new THREE.Group();
  for (const sx of [-1, 1]) {
    const sideLock = new THREE.Mesh(new THREE.CapsuleGeometry(0.28, 0.95, 4, 10), matHair);
    sideLock.position.set(sx * 1.05, 0.35, 0.15);
    sideLock.rotation.z = sx * 0.14;
    hairShort.add(sideLock);
  }
  bones['頭'].add(hairShort);

  const hairLong = new THREE.Group();
  const backSheetGeo = new THREE.CylinderGeometry(1.05, 1.48, 5.2, 16, 1, true, Math.PI * 0.65, Math.PI * 0.7);
  const backSheet = new THREE.Mesh(backSheetGeo, matHair);
  backSheet.position.set(0, -1.85, -0.32);
  hairLong.add(backSheet);
  const backWire = new THREE.LineSegments(new THREE.EdgesGeometry(backSheetGeo), matHoloWire);
  backWire.position.copy(backSheet.position);
  hairLong.add(backWire);
  bones['頭'].add(hairLong);

  const hairPonytail = new THREE.Group();
  const ponyTailMesh = new THREE.Mesh(new THREE.ConeGeometry(0.55, 3.6, 12), matHair);
  ponyTailMesh.position.set(0, 0.25, -1.55);
  ponyTailMesh.rotation.x = -2.45;
  hairPonytail.add(ponyTailMesh);
  bones['頭'].add(hairPonytail);

  const hairTwintails = new THREE.Group();
  for (const sx of [-1, 1]) {
    const twin = new THREE.Mesh(new THREE.ConeGeometry(0.46, 4.1, 12), matHair);
    twin.position.set(sx * 1.48, -0.55, -0.45);
    twin.rotation.z = sx * -0.28;
    twin.rotation.x = 3.02;
    hairTwintails.add(twin);
  }
  bones['頭'].add(hairTwintails);

  // ---- 四肢构建 ----
  for (const side of ['左', '右']) {
    const up = side + '腕';
    const el = side + 'ひじ';
    const wr = side + '手首';
    const jt = new THREE.Mesh(new THREE.SphereGeometry(0.58, 14, 12), matCloth);
    bones[up].add(jt);
    bones[up].add(makeLimbSegment(THREE, V(0, 0, 0), new THREE.Vector3().subVectors(absPos[el], absPos[up]), 0.37, matSkin));
    bones[el].add(makeLimbSegment(THREE, V(0, 0, 0), new THREE.Vector3().subVectors(absPos[wr], absPos[el]), 0.31, matSkin));
    const hand = new THREE.Mesh(new THREE.BoxGeometry(0.46, 0.88, 0.26), matSkin);
    hand.position.set(0, -0.36, 0);
    bones[wr].add(hand);
  }

  for (const side of ['左', '右']) {
    const hip = side + '足';
    const kn = side + 'ひざ';
    const an = side + '足首';
    bones[hip].add(makeLimbSegment(THREE, V(0, 0, 0), new THREE.Vector3().subVectors(absPos[kn], absPos[hip]), 0.58, matClothSub));
    bones[kn].add(makeLimbSegment(THREE, V(0, 0, 0), new THREE.Vector3().subVectors(absPos[an], absPos[kn]), 0.46, matSkin));
    const knee = new THREE.Mesh(new THREE.SphereGeometry(0.50, 12, 10), matSkin);
    bones[kn].add(knee);
    const foot = new THREE.Mesh(new THREE.BoxGeometry(0.58, 0.34, 1.46), matClothSub);
    foot.position.set(0, -0.12, 0.38);
    foot.castShadow = true;
    bones[an].add(foot);
  }

  // ---- L2 服饰体量全息层（伞裙 / 挺括西装外廓） ----
  const skirtGroup = new THREE.Group();
  const skirtGeo = new THREE.CylinderGeometry(1.18, 3.05, 4.15, 16, 1, true);
  const skirtMesh = new THREE.Mesh(skirtGeo, matHoloFill);
  skirtMesh.position.set(0, -2.15, 0);
  const skirtWire = new THREE.LineSegments(new THREE.WireframeGeometry(skirtGeo), matHoloWire);
  skirtWire.position.copy(skirtMesh.position);
  skirtGroup.add(skirtMesh, skirtWire);
  bones['下半身'].add(skirtGroup);

  const coatGroup = new THREE.Group();
  const coatGeo = new THREE.CylinderGeometry(1.48, 1.72, 4.1, 12, 1, true);
  const coatWire = new THREE.LineSegments(new THREE.EdgesGeometry(coatGeo), matHoloWire);
  coatWire.position.set(0, 1.85, -0.02);
  coatWire.scale.z = 0.78;
  coatGroup.add(coatWire);
  bones['上半身2'].add(coatGroup);

  // ---- L2 全息道具挂件（眼镜 / 双翼 / 尾巴 / 手持道具 / 坐墩） ----
  const glassesGroup = new THREE.Group();
  const rimGeo = new THREE.RingGeometry(0.24, 0.30, 16);
  const glassesMat = new THREE.MeshBasicMaterial({ color: 0xfacc15, side: THREE.DoubleSide });
  for (const gx of [-0.44, 0.44]) {
    const lens = new THREE.Mesh(rimGeo, glassesMat);
    lens.position.set(gx, 0.86, 1.24);
    glassesGroup.add(lens);
  }
  bones['頭'].add(glassesGroup);

  const wingsGroup = new THREE.Group();
  for (const sx of [-1, 1]) {
    const wPts = [
      V(0, 2.5, -0.6),
      V(sx * 3.8, 4.8, -1.8),
      V(sx * 5.2, 2.2, -2.2),
      V(sx * 2.6, 0.4, -1.4),
      V(0, 1.6, -0.6),
    ];
    const wGeo = new THREE.BufferGeometry().setFromPoints(wPts);
    const wLine = new THREE.Line(wGeo, matHoloWire);
    wingsGroup.add(wLine);
  }
  bones['上半身2'].add(wingsGroup);

  const tailPts = [V(0, -0.6, -0.6), V(0.4, -1.8, -2.2), V(1.1, -1.1, -3.4), V(1.5, -0.2, -3.9)];
  const tailLine = new THREE.Line(new THREE.BufferGeometry().setFromPoints(tailPts), matHoloWire);
  bones['下半身'].add(tailLine);

  const handheldGroup = new THREE.Group();
  const rod = new THREE.Mesh(
    new THREE.CylinderGeometry(0.09, 0.09, 6.2, 8),
    new THREE.MeshBasicMaterial({ color: 0x7dd3fc, transparent: true, opacity: 0.78 }),
  );
  rod.position.set(0, -0.5, 1.8);
  rod.rotation.x = Math.PI / 2.3;
  handheldGroup.add(rod);
  bones['右手首'].add(handheldGroup);

  // 坐姿全息支撑方墩（挂在 root 下，跟随脚下地面）
  const seatGeo = new THREE.BoxGeometry(3.2, 5.1, 3.0);
  const seatEdges = new THREE.LineSegments(new THREE.EdgesGeometry(seatGeo), matHoloWire);
  seatEdges.position.set(0, 2.55, -0.55);
  root.add(seatEdges);

  // 脚底身份光环
  const ringGeo = new THREE.RingGeometry(2.15, 2.38, 36);
  ringGeo.rotateX(-Math.PI / 2);
  const ringMat = new THREE.MeshBasicMaterial({
    color: 0x38bdf8,
    transparent: true,
    opacity: 0.55,
    side: THREE.DoubleSide,
  });
  const baseRing = new THREE.Mesh(ringGeo, ringMat);
  baseRing.position.y = 0.03;
  root.add(baseRing);

  // ---- 6 大骨骼引线锚点（供双轨 45° 折线引线精确追踪） ----
  const anchors = {};
  const addAnchor = (key, boneName, offset) => {
    const a = new THREE.Object3D();
    a.position.set(offset[0], offset[1], offset[2]);
    bones[boneName].add(a);
    anchors[key] = a;
  };
  addAnchor('role', '頭', [0, 2.18, 0]);
  addAnchor('hair', '頭', [0.95, 1.05, -0.35]);
  addAnchor('face', '頭', [-0.65, 0.78, 1.12]);
  addAnchor('outfit', '上半身2', [1.18, 1.95, 0.55]);
  addAnchor('gear', '右手首', [0, -0.45, 0.2]);
  addAnchor('action', '腰', [-1.05, -1.35, 0.45]);

  return {
    root,
    bones,
    anchors,
    materials: { matSkin, matCloth, matClothSub, matHair, matHoloWire, matHoloFill, ringMat },
    parts: {
      chest, shoulderCap, pelvis,
      gazeCone, hairMedium, hairShort, hairLong, hairPonytail, hairTwintails,
      skirtGroup, coatGroup, glassesGroup, wingsGroup, tailLine, handheldGroup, seatEdges, baseRing,
    },
    state: {
      targetPos: new THREE.Vector3(0, 0, 0),
      targetRootY: 0,
      targetRootRx: 0,
      targetBodyYaw: 0,
      curBodyYaw: 0,
    },
  };
}

/** 将最新解析的 ActorSpec 写入角色目标状态（材质颜色与显隐立即平滑响应，骨骼四元数交由帧循环插值）。 */
export function applyActorSpec(THREE, actorObj, spec, isFocused = true) {
  const { bones, materials, parts, state } = actorObj;
  const feat = spec.features;

  // 站位与姿态根高度
  state.targetPos.set(spec.position.x, 0, spec.position.z);
  state.targetBodyYaw = (spec.position.bodyYawDeg || 0) * (Math.PI / 180);
  state.targetRootY = spec.pose.rootYOffset || 0;
  state.targetRootRx = spec.pose.rootRx || 0;

  // 性别体态比例
  const bs = feat.bodyScale;
  parts.chest.scale.set(bs.shoulderX, 1, 0.72);
  parts.shoulderCap.scale.set(bs.shoulderX * 1.02, 0.48, 0.72);
  parts.pelvis.scale.set(bs.hipX, 1, 0.76);
  actorObj.root.scale.set(1, bs.heightY, 1);

  // 发长几何与颜色
  materials.matHair.color.set(feat.hairHex);
  parts.hairShort.visible = feat.hairStyle === 'short';
  parts.hairMedium.visible = feat.hairStyle === 'medium' || feat.hairStyle === 'ponytail';
  parts.hairLong.visible = feat.hairStyle === 'long';
  parts.hairPonytail.visible = feat.hairStyle === 'ponytail';
  parts.hairTwintails.visible = feat.hairStyle === 'twintails';

  // 服饰体量与颜色
  materials.matCloth.color.set(feat.clothHex);
  materials.matHoloFill.color.set(feat.clothHex);
  parts.skirtGroup.visible = feat.outfitShape === 'gown_skirt';
  parts.coatGroup.visible = feat.outfitShape === 'coat_blazer';
  materials.matCloth.opacity = feat.outfitShape === 'swim_bodysuit' ? 0.65 : 0.90;

  // 全息道具与视线锥
  parts.glassesGroup.visible = !!feat.props.glasses;
  parts.wingsGroup.visible = !!feat.props.wings;
  parts.tailLine.visible = !!feat.props.tail;
  parts.handheldGroup.visible = !!feat.props.handheld;
  parts.seatEdges.visible = !!spec.pose.showSeat;
  parts.gazeCone.visible = !!spec.gaze.showCone;

  // 焦点光环高亮区分 P1 / P2
  materials.ringMat.color.setHex(isFocused ? 0x38bdf8 : 0x64748b);
  materials.ringMat.opacity = isFocused ? 0.72 : 0.28;

  // 计算每根骨骼的目标四元数（母姿态 + 颈头动态眼神追焦叠加）
  const eulerTmp = new THREE.Euler(0, 0, 0, 'XYZ');
  const poseBones = spec.pose.bones || {};
  for (const [bName, bNode] of Object.entries(bones)) {
    const baseRot = poseBones[bName] || [0, 0, 0];
    let rx = baseRot[0] || 0;
    let ry = baseRot[1] || 0;
    let rz = baseRot[2] || 0;
    if (bName === '首' && spec.gaze?.neck) {
      rx += spec.gaze.neck[0];
      ry += spec.gaze.neck[1];
      rz += spec.gaze.neck[2];
    } else if (bName === '頭' && spec.gaze?.head) {
      rx += spec.gaze.head[0];
      ry += spec.gaze.head[1];
      rz += spec.gaze.head[2];
    }
    eulerTmp.set(rx, ry, rz, 'XYZ');
    bNode.userData.targetQuat.setFromEuler(eulerTmp);
  }
}

/** 单步推进角色骨骼与站位平滑插值，返回本帧剩余最大运动差值（用于静止自动休眠判断）。 */
export function stepActorAnimation(actorObj, alpha = 0.18) {
  let maxDiff = 0;
  const { root, bones, state } = actorObj;

  const dx = state.targetPos.x - root.position.x;
  const dz = state.targetPos.z - root.position.z;
  root.position.x += dx * alpha;
  root.position.z += dz * alpha;
  maxDiff = Math.max(maxDiff, Math.abs(dx), Math.abs(dz));

  const dYaw = state.targetBodyYaw - state.curBodyYaw;
  state.curBodyYaw += dYaw * alpha;
  root.rotation.y = state.curBodyYaw;
  maxDiff = Math.max(maxDiff, Math.abs(dYaw));

  const center = bones['センター'];
  if (center) {
    const restY = center.userData.restPos.y;
    const targetY = restY + state.targetRootY;
    const dy = targetY - center.position.y;
    center.position.y += dy * alpha;
    const drx = state.targetRootRx - center.rotation.x;
    center.rotation.x += drx * alpha;
    maxDiff = Math.max(maxDiff, Math.abs(dy), Math.abs(drx));
  }

  for (const bNode of Object.values(bones)) {
    const tq = bNode.userData.targetQuat;
    if (!tq) continue;
    const dot = Math.min(1, Math.abs(bNode.quaternion.dot(tq)));
    const ang = 2 * Math.acos(dot);
    if (ang > 1e-4) {
      bNode.quaternion.slerp(tq, alpha);
      maxDiff = Math.max(maxDiff, ang);
    }
  }
  return maxDiff;
}
