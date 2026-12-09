/* Visualisasi 3D lahan Hanjeli: pot hitam di lantai beton dengan irigasi tetes
   (mengikuti kondisi lahan nyata). Three.js + OrbitControls.
   Skala: 1 unit = 10 cm. Umur/tinggi/fase memakai DT yang sama dengan 2D (estimasi). */
import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";

const pane = document.getElementById("pane-3d");
const host = document.getElementById("stage3d");
const $ = (id) => document.getElementById(id);
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));

function rng(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6D2B79F5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

// Pot: diameter atas ~34 cm, tinggi ~23 cm. Media tanam (sekam + arang) terisi sampai ~3 cm di bawah bibir.
const COL_GAP = 5.0, ROW_GAP = 4.4;
const POT_H = 2.3, MEDIA_BOTTOM = 0.18, MEDIA_TOP = 2.0;
const ROOTS_PER_POT = 12, ROOT_SEGS = 7;
const CAM_HOME = { pos: new THREE.Vector3(18, 15, 26), target: new THREE.Vector3(0, 3, 1) };
const PRESETS = {
  side: { pos: new THREE.Vector3(0, 4, 42), target: new THREE.Vector3(0, 4, 0) },
  top: { pos: new THREE.Vector3(0, 80, 0.1), target: new THREE.Vector3(0, 0, 0) },
};

let started = false, running = false, renderer, scene, camera, controls, raf = 0, needsUpdate = true;
let pots = [], culms = [];
let stemMesh, leafMesh, beadMesh, stalkMesh, rootMesh;
let potMat, mediaSideMat, mediaTopMat, pendingDay = null;
// simulasi air
let waterCurves = { main: [], branch: [] }, emitters = [], beads = [], drops = [];
let beadMeshW, dropMesh, sheenMesh, sheenMat, wet = 0, waterT = 0, previewOn = false, irrState = null;
const clock = new THREE.Clock();
const DROPS_PER_EMITTER = 12, GRAV = 6;
const dummy = new THREE.Object3D(), tmpV = new THREE.Vector3(), up = new THREE.Vector3(0, 1, 0);

// ---------- tekstur prosedural ----------
function canvasTexture(draw, repeatX, repeatY) {
  const c = document.createElement("canvas"); c.width = c.height = 256;
  draw(c.getContext("2d"), 256);
  const t = new THREE.CanvasTexture(c);
  t.wrapS = t.wrapT = THREE.RepeatWrapping; t.repeat.set(repeatX, repeatY);
  t.colorSpace = THREE.SRGBColorSpace; t.anisotropy = 4;
  return t;
}
function concreteTexture() {
  return canvasTexture((g, n) => {
    const r = rng(5);
    g.fillStyle = "#b3b4b0"; g.fillRect(0, 0, n, n);
    for (let i = 0; i < 1800; i++) {
      const v = 120 + Math.floor(r() * 80);
      g.fillStyle = `rgba(${v},${v},${v - 3},${0.12 + r() * 0.18})`;
      g.fillRect(r() * n, r() * n, 1 + r() * 3, 1 + r() * 3);
    }
  }, 45, 45);
}
function mediaTopTexture() { // sekam padi + potongan arang
  return canvasTexture((g, n) => {
    const r = rng(9);
    g.fillStyle = "#b98f5e"; g.fillRect(0, 0, n, n);
    for (let i = 0; i < 1400; i++) {
      g.fillStyle = ["#d9b883", "#c79c66", "#e6cc9d", "#a47a4a"][Math.floor(r() * 4)];
      g.save(); g.translate(r() * n, r() * n); g.rotate(r() * 6.28);
      g.fillRect(0, 0, 3 + r() * 6, 1.5 + r() * 1.5); g.restore();
    }
    for (let i = 0; i < 90; i++) {
      g.fillStyle = r() < 0.5 ? "#1c1917" : "#2b2623";
      g.fillRect(r() * n, r() * n, 4 + r() * 9, 3 + r() * 7);
    }
  }, 1, 1);
}
function mediaSideTexture() {
  return canvasTexture((g, n) => {
    const r = rng(13);
    g.fillStyle = "#9c7a4f"; g.fillRect(0, 0, n, n);
    for (let i = 0; i < 900; i++) {
      g.fillStyle = r() < 0.2 ? "#1f1b18" : ["#c79c66", "#7d5f3b", "#d9b883"][Math.floor(r() * 3)];
      g.fillRect(r() * n, r() * n, 2 + r() * 6, 2 + r() * 4);
    }
  }, 3, 1);
}

// ---------- geometri ----------
function leafGeometry() {
  const N = 8, pos = [], idx = [];
  for (let i = 0; i <= N; i++) {
    const t = i / N, y = 0.75 * t - 0.9 * t * t, w = Math.sin(Math.PI * Math.pow(t, 0.7)) * 0.5;
    [-1, 1].forEach((s) => pos.push(t, y - 0.07 * Math.abs(w), s * w));
  }
  for (let i = 0; i < N; i++) { const a = i * 2; idx.push(a, a + 1, a + 2, a + 1, a + 3, a + 2); }
  const g = new THREE.BufferGeometry();
  g.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3));
  g.setIndex(idx); g.computeVertexNormals();
  return g;
}
function potGeometry() {
  const pts = [[0.0, 0.0], [1.0, 0.0], [1.12, 0.08], [1.66, 2.18], [1.8, 2.26], [1.8, 2.36], [1.7, 2.38], [1.64, 2.3], [1.16, 0.2], [0.0, 0.2]]
    .map(([x, y]) => new THREE.Vector2(x, y));
  return new THREE.LatheGeometry(pts, 32);
}

// ---------- tata letak pot (dari konfigurasi server) ----------
function computeLayout(columns) {
  const r = rng(77), out = [];
  columns.forEach((n, c) => {
    const cx = (c - (columns.length - 1) / 2) * COL_GAP, zOff = (r() - 0.5) * 1.2;
    for (let i = 0; i < n; i++) {
      out.push({
        col: c, row: i, rows: n,
        x: cx + (r() - 0.5) * 0.5,
        z: (i - (n - 1) / 2) * ROW_GAP + zOff + (r() - 0.5) * 0.5,
        seed: Math.floor(r() * 1e6),
      });
    }
  });
  return out;
}

// ---------- adegan ----------
function buildScene() {
  const DT = window.DT;
  scene = new THREE.Scene();
  scene.background = new THREE.Color(0xcfe3ee);
  scene.fog = new THREE.Fog(0xcfe3ee, 100, 240);

  scene.add(new THREE.HemisphereLight(0xe3f1ff, 0x8d8b84, 0.8));
  const sun = new THREE.DirectionalLight(0xfff4de, 2.0);
  sun.position.set(26, 50, 22); sun.castShadow = true;
  sun.shadow.mapSize.set(2048, 2048);
  Object.assign(sun.shadow.camera, { left: -34, right: 34, top: 34, bottom: -34, near: 5, far: 150 });
  sun.shadow.bias = -0.0006; sun.shadow.normalBias = 0.04;
  scene.add(sun);

  // lantai beton + bercak basah
  const floor = new THREE.Mesh(new THREE.CircleGeometry(260, 48),
    new THREE.MeshStandardMaterial({ map: concreteTexture(), roughness: 0.95 }));
  floor.rotation.x = -Math.PI / 2; floor.receiveShadow = true; scene.add(floor);
  const wr = rng(31);
  for (let i = 0; i < 9; i++) {
    const m = new THREE.Mesh(new THREE.CircleGeometry(0.8 + wr() * 2.2, 20),
      new THREE.MeshStandardMaterial({ color: 0x3f4745, roughness: 0.25, transparent: true, opacity: 0.16,
        polygonOffset: true, polygonOffsetFactor: -2 }));
    m.rotation.x = -Math.PI / 2; m.position.set((wr() - 0.5) * 30, 0.02, (wr() - 0.5) * 38);
    m.scale.set(1 + wr() * 0.8, 1, 1); scene.add(m);
  }

  pots = computeLayout(DT.layout ? DT.layout.pot_columns : [6, 6, 6, 7]);

  // pot (instans) + media tanam di dalamnya
  potMat = new THREE.MeshStandardMaterial({ color: 0x1b1c1e, roughness: 0.45, side: THREE.DoubleSide, metalness: 0.05 });
  const potMesh = new THREE.InstancedMesh(potGeometry(), potMat, pots.length);
  const mediaGeo = new THREE.CylinderGeometry(1.6, 1.13, MEDIA_TOP - MEDIA_BOTTOM, 28);
  mediaGeo.translate(0, (MEDIA_TOP + MEDIA_BOTTOM) / 2, 0);
  mediaSideMat = new THREE.MeshStandardMaterial({ map: mediaSideTexture(), roughness: 1 });
  const mediaTop = new THREE.MeshStandardMaterial({ map: mediaTopTexture(), roughness: 1 });
  mediaTopMat = mediaTop;
  const mediaMesh = new THREE.InstancedMesh(mediaGeo, [mediaSideMat, mediaTop, mediaSideMat], pots.length);
  pots.forEach((p, i) => {
    dummy.position.set(p.x, 0, p.z); dummy.rotation.set(0, 0, 0); dummy.scale.set(1, 1, 1); dummy.updateMatrix();
    potMesh.setMatrixAt(i, dummy.matrix); mediaMesh.setMatrixAt(i, dummy.matrix);
  });
  [potMesh, mediaMesh].forEach((m) => { m.castShadow = true; m.receiveShadow = true; scene.add(m); });

  buildIrrigation();
  buildWater();

  // tiang ukur 200 cm (pita tiap 50 cm)
  const xMin = -(pots.length ? 1 : 0) * ((DT.layout.pot_columns.length - 1) / 2) * COL_GAP - 4.5;
  for (let i = 0; i < 4; i++) {
    const seg = new THREE.Mesh(new THREE.CylinderGeometry(0.16, 0.16, 5, 8),
      new THREE.MeshStandardMaterial({ color: i % 2 ? 0xf2f2f2 : 0xd9402f, roughness: 0.6 }));
    seg.position.set(xMin, 2.5 + i * 5, 17); seg.castShadow = true; scene.add(seg);
  }

  buildPlants();
}

// selang tetes hitam, emitter merah, dan pipa PVC suplai
function buildIrrigation() {
  const black = new THREE.MeshStandardMaterial({ color: 0x111214, roughness: 0.5 });
  const red = new THREE.MeshStandardMaterial({ color: 0xd62b1f, roughness: 0.5 });
  const pvc = new THREE.MeshStandardMaterial({ color: 0xb9c7cf, roughness: 0.45 });
  waterCurves = { main: [], branch: [] }; emitters = [];
  const tube = (pts, rad, mat, store) => {
    const curve = new THREE.CatmullRomCurve3(pts);
    const m = new THREE.Mesh(new THREE.TubeGeometry(curve, pts.length * 6, rad, 6, false), mat);
    m.castShadow = true; scene.add(m); if (store) store.push(curve); return m;
  };
  const zs = pots.map((p) => p.z), xs = pots.map((p) => p.x);
  const zBack = Math.min(...zs) - 3.8, xL = Math.min(...xs) - 3, xR = Math.max(...xs) + 3.5;
  const pipe = new THREE.Mesh(new THREE.CylinderGeometry(0.2, 0.2, xR - xL, 12), pvc);
  pipe.rotation.z = Math.PI / 2; pipe.position.set((xL + xR) / 2, 0.45, zBack); pipe.castShadow = true; scene.add(pipe);
  const colCount = pots[pots.length - 1].col + 1;
  for (let c = 0; c < colCount; c++) {
    const list = pots.filter((p) => p.col === c);
    const lx = list[0].x + 2.2;
    const main = [new THREE.Vector3(lx, 0.45, zBack)];
    list.forEach((p, i) => main.push(new THREE.Vector3(lx + Math.sin(i * 1.7) * 0.15, 0.09, p.z)));
    tube(main, 0.07, black, waterCurves.main);
    list.forEach((p) => {                      // cabang melewati bibir pot ke emitter merah
      tube([new THREE.Vector3(lx, 0.09, p.z), new THREE.Vector3(p.x + 1.95, 1.0, p.z),
        new THREE.Vector3(p.x + 1.78, 2.42, p.z), new THREE.Vector3(p.x + 1.1, 2.08, p.z)], 0.045, black, waterCurves.branch);
      emitters.push({ pos: new THREE.Vector3(p.x + 1.1, 2.12, p.z), cx: p.x, cz: p.z });
      const e = new THREE.Mesh(new THREE.CylinderGeometry(0.1, 0.1, 0.2, 8), red);
      e.position.set(p.x + 1.1, 2.12, p.z); scene.add(e);
    });
  }
}

// ---------- simulasi air penyiraman ----------
function buildWater() {
  const sph = new THREE.SphereGeometry(1, 8, 6);
  // air yang mengalir di dalam selang (butiran biru bergerak sepanjang selang)
  beads = [];
  waterCurves.main.forEach((c) => { for (let i = 0; i < 8; i++) beads.push({ curve: c, ph: i / 8, sp: 0.1 }); });
  waterCurves.branch.forEach((c) => { for (let i = 0; i < 3; i++) beads.push({ curve: c, ph: i / 3 + Math.random() * 0.1, sp: 0.45 }); });
  beadMeshW = new THREE.InstancedMesh(sph, new THREE.MeshStandardMaterial({
    color: 0x66c2ff, emissive: 0x1b6cb0, emissiveIntensity: 0.7, roughness: 0.2 }), beads.length);
  beadMeshW.frustumCulled = false; beadMeshW.visible = false; scene.add(beadMeshW);

  // semburan dari emitter ke media tanam
  drops = [];
  emitters.forEach((e) => { for (let k = 0; k < DROPS_PER_EMITTER; k++) drops.push({ e, a: 1, life: 0, v: [0, 0, 0] }); });
  dropMesh = new THREE.InstancedMesh(sph, new THREE.MeshStandardMaterial({
    color: 0x8fd3ff, emissive: 0x2a82c4, emissiveIntensity: 0.4, transparent: true, opacity: 0.9, roughness: 0.1 }), drops.length);
  dropMesh.frustumCulled = false; dropMesh.count = 0; scene.add(dropMesh);

  // permukaan media yang basah (kilap biru tipis)
  sheenMat = new THREE.MeshStandardMaterial({ color: 0x4aa3e0, transparent: true, opacity: 0, roughness: 0.1, depthWrite: false });
  sheenMesh = new THREE.InstancedMesh(new THREE.CircleGeometry(1.58, 28), sheenMat, pots.length);
  pots.forEach((p, i) => {
    dummy.position.set(p.x, MEDIA_TOP + 0.012, p.z); dummy.rotation.set(-Math.PI / 2, 0, 0); dummy.scale.set(1, 1, 1);
    dummy.updateMatrix(); sheenMesh.setMatrixAt(i, dummy.matrix);
  });
  dummy.rotation.set(0, 0, 0);
  sheenMesh.frustumCulled = false; scene.add(sheenMesh);
}

const waterActive = () => previewOn || (irrState && irrState.state === "on");

function respawn(d) {
  const vx = 0.7 + Math.random() * 0.9, vy = 1.6 + Math.random();
  d.v = [-vx, vy, (Math.random() - 0.5) * 0.9];
  d.life = (vy + Math.sqrt(vy * vy + 2 * GRAV * 0.1)) / GRAV;     // sampai kembali ke permukaan media
  d.a = -Math.random() * 0.5;                                      // jeda acak agar tidak serempak
}

// Mengembalikan true selama masih ada gerakan yang perlu dirender.
function animateWater(dt) {
  if (!beadMeshW) return false;
  const active = waterActive();
  waterT += dt;
  wet = clamp(wet + (active ? 0.35 : -0.04) * dt, 0, 1);
  mediaTopMat.color.setScalar(1 - 0.45 * wet);                     // media tampak lebih gelap saat basah
  sheenMat.opacity = wet * 0.38;

  beadMeshW.visible = active;
  if (active) {
    beads.forEach((b, i) => {
      b.curve.getPointAt((b.ph + waterT * b.sp) % 1, tmpV);
      dummy.position.copy(tmpV); dummy.scale.setScalar(0.1); dummy.updateMatrix();
      beadMeshW.setMatrixAt(i, dummy.matrix);
    });
    beadMeshW.instanceMatrix.needsUpdate = true;
  }

  let alive = 0;
  drops.forEach((d, i) => {
    if (d.a >= d.life) { if (!active) { dummy.scale.set(0, 0, 0); dummy.updateMatrix(); dropMesh.setMatrixAt(i, dummy.matrix); return; } respawn(d); }
    d.a += dt;
    if (d.a < 0) { dummy.scale.set(0, 0, 0); }
    else {
      const t = d.a; alive++;
      dummy.position.set(d.e.pos.x + d.v[0] * t, d.e.pos.y + d.v[1] * t - 0.5 * GRAV * t * t, d.e.pos.z + d.v[2] * t);
      dummy.scale.setScalar(0.09);
    }
    dummy.updateMatrix(); dropMesh.setMatrixAt(i, dummy.matrix);
  });
  dropMesh.count = drops.length; dropMesh.instanceMatrix.needsUpdate = true;
  return active || alive > 0 || wet > 0.002;
}

function updateOverlay() {
  const el = $("irr-overlay"), tx = $("irr-overlay-text");
  if (!el) return;
  el.className = "irr-overlay";
  if (previewOn) { el.classList.add("preview"); tx.textContent = "Pratinjau animasi air (simulasi, bukan data pompa)"; return; }
  const ir = irrState;
  if (!ir) { tx.textContent = "Status pompa: memuat…"; return; }
  if (ir.state === "on") el.classList.add("on");
  tx.textContent = ir.state === "on" ? "💧 " + ir.label : ir.label;
}

function buildPlants() {
  const r = rng(2024);
  culms = [];
  pots.forEach((p) => {
    p.lag = Math.floor(r() * 9);                 // sebagian pot berkecambah sedikit lebih lambat
    p.hf = 0.82 + r() * 0.28;
    p.n = 2 + (r() < 0.5 ? 1 : 0);               // 2-3 batang per pot
    p.roots = Array.from({ length: ROOTS_PER_POT }, () => ({ ang: r() * 6.28, spread: 0.3 + r() * 0.7, len: 0.6 + r() * 0.4, wob: r() * 6.28 }));
    for (let k = 0; k < p.n; k++) {
      culms.push({
        pot: p, k, ang: r() * 6.28, off: 0.15 + r() * 0.35, lean: [(r() - 0.5) * 0.9, (r() - 0.5) * 0.9],
        hf: p.hf * (k === 0 ? 1 : 0.86 - 0.05 * k + r() * 0.05), rnd: Array.from({ length: 40 }, r),
      });
    }
  });
  const C = culms.length, maxNodes = 16;
  const stemGeo = new THREE.CylinderGeometry(0.55, 1, 1, 7); stemGeo.translate(0, 0.5, 0);
  const stalkGeo = new THREE.CylinderGeometry(0.5, 0.5, 1, 4); stalkGeo.translate(0, 0.5, 0);
  const green = new THREE.MeshStandardMaterial({ color: 0x6a9c48, roughness: 0.8 });
  stemMesh = new THREE.InstancedMesh(stemGeo, green, C);
  leafMesh = new THREE.InstancedMesh(leafGeometry(), new THREE.MeshStandardMaterial({ side: THREE.DoubleSide, roughness: 0.7 }), C * maxNodes);
  stalkMesh = new THREE.InstancedMesh(stalkGeo, green, C * 4);
  beadMesh = new THREE.InstancedMesh(new THREE.SphereGeometry(0.5, 10, 8),
    new THREE.MeshStandardMaterial({ color: 0xc4beac, roughness: 0.45 }), C * 12);
  [stemMesh, leafMesh, stalkMesh, beadMesh].forEach((m) => { m.castShadow = true; m.receiveShadow = true; m.frustumCulled = false; scene.add(m); });
  leafMesh.instanceColor = new THREE.InstancedBufferAttribute(new Float32Array(C * maxNodes * 3), 3);

  const rootGeo = new THREE.CylinderGeometry(0.6, 1, 1, 4); rootGeo.translate(0, 0.5, 0);
  rootMesh = new THREE.InstancedMesh(rootGeo, new THREE.MeshStandardMaterial({ color: 0xf3e9cf, roughness: 0.9 }), pots.length * ROOTS_PER_POT * ROOT_SEGS);
  rootMesh.frustumCulled = false; scene.add(rootMesh);
}

// ---------- pembaruan menurut umur ----------
function updateGrowth(day) {
  const DT = window.DT, vs = DT.visual(day);
  const lerpC = (a, b, t) => new THREE.Color(a).lerp(new THREE.Color(b), t);
  const leafLight = lerpC(0x3e8e42, 0xa89c46, vs.senescence), leafDark = lerpC(0x2e7034, 0x8c7e3a, vs.senescence);
  const stemCol = lerpC(0x60964a, 0x96964f, vs.senescence);
  stemMesh.material.color.copy(stemCol); stalkMesh.material.color.copy(stemCol);
  beadMesh.material.color.setRGB(vs.grain[0] / 255, vs.grain[1] / 255, vs.grain[2] / 255).convertSRGBToLinear();
  let ls = 0, bs = 0, ts = 0, ss = 0;

  culms.forEach((cm) => {
    const pd = Math.max(0, day - cm.pot.lag);               // umur efektif pot ini
    const hCm = DT.heightAt(pd) * cm.hf * (pd < 18 && cm.k > 0 ? 0 : 1);
    if (hCm <= 0.3) { dummy.scale.set(0, 0, 0); dummy.updateMatrix(); stemMesh.setMatrixAt(ts++, dummy.matrix); return; }
    const hU = hCm / 10, bx = cm.pot.x + Math.cos(cm.ang) * cm.off, bz = cm.pot.z + Math.sin(cm.ang) * cm.off;
    const lean = 0.05 * Math.min(1, hU / 8);
    const dir = tmpV.set(cm.lean[0] * lean, 1, cm.lean[1] * lean).normalize().clone();
    const radius = clamp(0.07 + hCm * 0.0022, 0.07, 0.33);
    const base = new THREE.Vector3(bx, MEDIA_TOP, bz);

    dummy.position.copy(base); dummy.rotation.set(0, 0, 0);
    dummy.quaternion.setFromUnitVectors(up, dir);
    dummy.scale.set(radius, hU, radius); dummy.updateMatrix();
    stemMesh.setMatrixAt(ts++, dummy.matrix);

    const nodes = Math.floor(hCm / 14), young = hCm < 30 ? 0.5 * (1 - hCm / 30) : 0;
    for (let i = 0; i <= nodes; i++) {
      const nodeCm = i * 14 + 4, t = clamp(nodeCm / hCm, 0, 1);
      const p = base.clone().addScaledVector(dir, t * hU);
      const lf = clamp((hCm - nodeCm) / 38, 0.12, 1);
      const posScale = 0.45 + 0.55 * Math.sin(Math.PI * clamp(0.15 + 0.85 * Math.pow(1 - t, 0.7), 0, 1));
      const L = (Math.min(58, 6 + 0.55 * hCm) * lf * posScale) / 10 * 1.15;
      if (L < 0.12) continue;
      const rr = cm.rnd, az = i * 2.4 + rr[i % 40] * 0.5 + cm.ang;
      dummy.position.copy(p);
      dummy.rotation.set(0, az, 0.15 + 0.35 * t + young + rr[(i + 7) % 40] * 0.15);  // bibit: daun lebih tegak
      dummy.scale.set(L, L, L * 0.10); dummy.updateMatrix();
      leafMesh.setMatrixAt(ls, dummy.matrix);
      leafMesh.setColorAt(ls, i % 3 ? leafLight : leafDark);
      ls++;
      if (vs.malai > 0 && pd >= DT.phaseRange("Generatif")[0] && t > 0.82) addMalai(p, az + 3.1, 1.0, vs.malai);
    }
    if (vs.malai > 0 && pd >= DT.phaseRange("Generatif")[0]) addMalai(base.clone().addScaledVector(dir, hU).add(new THREE.Vector3(0, -0.1, 0)), cm.ang, 1.15, vs.malai);
    dummy.rotation.set(0, 0, 0);
  });

  function addMalai(p, az, scale, f) {
    const len = 1.5 * scale * f, ox = Math.cos(az) * len * 0.6, oz = Math.sin(az) * len * 0.6;
    dummy.position.copy(p); dummy.quaternion.setFromUnitVectors(up, tmpV.set(ox, len * 0.6, oz).normalize());
    dummy.scale.set(0.05, len, 0.05); dummy.updateMatrix(); stalkMesh.setMatrixAt(ss++, dummy.matrix);
    for (let i = 0; i < 3; i++) {
      dummy.quaternion.identity();
      dummy.position.set(p.x + ox + Math.cos(az) * i * 0.12, p.y + len * 0.6 - i * 0.5 * f * scale, p.z + oz + Math.sin(az) * i * 0.12);
      dummy.scale.set(0.3 * scale * f, 0.42 * scale * f, 0.3 * scale * f); dummy.updateMatrix();
      beadMesh.setMatrixAt(bs++, dummy.matrix);
    }
  }

  stemMesh.count = ts; leafMesh.count = ls; stalkMesh.count = ss; beadMesh.count = bs;
  [stemMesh, leafMesh, stalkMesh, beadMesh].forEach((m) => { m.instanceMatrix.needsUpdate = true; });
  leafMesh.instanceColor.needsUpdate = true;

  // akar: berkembang di dalam media pot menurut umur
  let rs = 0;
  const a = new THREE.Vector3(), b = new THREE.Vector3(), d = new THREE.Vector3();
  pots.forEach((p) => {
    const age = clamp(Math.max(0, day - p.lag) / 80, 0, 1);
    if (Math.max(0, day - p.lag) < 1) return;
    const depth = (MEDIA_TOP - MEDIA_BOTTOM - 0.1) * Math.pow(age, 0.6);
    const pt = (rt, t, out) => {
      const sp = Math.min(1.05 - 0.3 * t, rt.spread * (0.25 + 0.9 * age) * t * 1.3);
      return out.set(p.x + Math.cos(rt.ang) * sp + Math.sin(rt.wob + t * 6) * 0.05 * t,
        MEDIA_TOP - 0.05 - depth * rt.len * t, p.z + Math.sin(rt.ang) * sp);
    };
    p.roots.forEach((rt) => {
      for (let sg = 0; sg < ROOT_SEGS; sg++) {
        pt(rt, sg / ROOT_SEGS, a); pt(rt, (sg + 1) / ROOT_SEGS, b);
        d.subVectors(b, a); const len = d.length();
        if (len < 1e-4) continue;
        const r = 0.05 * (1 - 0.55 * sg / ROOT_SEGS);
        dummy.position.copy(a); dummy.quaternion.setFromUnitVectors(up, d.normalize());
        dummy.scale.set(r, len, r); dummy.updateMatrix();
        rootMesh.setMatrixAt(rs++, dummy.matrix);
      }
    });
  });
  rootMesh.count = rs; rootMesh.instanceMatrix.needsUpdate = true;
  needsUpdate = true;
}

function updateInfo(day) {
  const DT = window.DT, ph = DT.phaseAt(day);
  $("t3-hst").textContent = Math.round(day);
  $("t3-phase").textContent = ph.name;
  $("t3-height").textContent = DT.heightAt(day).toFixed(0);
  $("t3-slider").value = Math.round(day);
}

// ---------- renderer, kamera, kontrol ----------
function init() {
  try {
    renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: "high-performance" });
  } catch (e) {
    host.innerHTML = '<div class="twin-placeholder">WebGL tidak tersedia di perangkat/browser ini, sehingga tampilan 3D tidak dapat ditampilkan. Gunakan 2D View.</div>';
    return false;
  }
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.shadowMap.enabled = true; renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.domElement.style.cssText = "width:100%;height:100%;display:block;touch-action:none;outline:none";
  renderer.domElement.tabIndex = 0;
  renderer.domElement.setAttribute("aria-label", "Visualisasi 3D lahan Hanjeli dalam pot. Seret untuk memutar, klik kanan atau dua jari untuk menggeser, scroll untuk zoom.");
  host.appendChild(renderer.domElement);

  camera = new THREE.PerspectiveCamera(45, 1, 0.5, 600);
  buildScene();

  controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true; controls.dampingFactor = 0.08;
  controls.enablePan = true; controls.screenSpacePanning = true;
  controls.minDistance = 8; controls.maxDistance = 140;
  controls.maxPolarAngle = Math.PI * 0.495;          // kamera tidak masuk ke bawah lantai
  controls.autoRotateSpeed = 1.2;
  controls.addEventListener("change", () => { needsUpdate = true; });
  resetCamera();

  // Scroll halaman tetap normal sampai kanvas diklik (agar tidak mengganggu dashboard).
  controls.enableZoom = false;
  renderer.domElement.addEventListener("pointerdown", () => { controls.enableZoom = true; });
  document.addEventListener("pointerdown", (e) => { if (!renderer.domElement.contains(e.target)) controls.enableZoom = false; });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") controls.enableZoom = false; });

  new ResizeObserver(resize).observe(host);
  resize();
  return true;
}

function resize() {
  if (!renderer) return;
  const w = host.clientWidth, h = host.clientHeight;
  if (!w || !h) return;
  renderer.setSize(w, h, false);
  camera.aspect = w / h;
  camera.fov = w / h < 1 ? 60 : 45;                  // layar sempit (mobile): sudut lebih lebar
  camera.updateProjectionMatrix(); needsUpdate = true;
}

function resetCamera() {
  // Bingkai awal menyesuaikan tinggi tanaman saat ini agar seluruh lahan tetap terlihat.
  const h = window.DT ? window.DT.heightAt(window.DT.day) : 0, f = h / 200;
  const target = CAM_HOME.target.clone().setY(CAM_HOME.target.y + 6 * f);
  camera.position.copy(target).addScaledVector(CAM_HOME.pos.clone().sub(CAM_HOME.target), 1 + 0.8 * f);
  controls.target.copy(target);
  controls.update(); needsUpdate = true;
}
function setPreset(name) {
  const p = PRESETS[name];
  camera.position.copy(p.pos); controls.target.copy(p.target);
  controls.update(); needsUpdate = true;
}
function zoomBy(f) {
  const off = camera.position.clone().sub(controls.target);
  const d = clamp(off.length() * f, controls.minDistance, controls.maxDistance);
  camera.position.copy(controls.target).add(off.setLength(d));
  controls.update(); needsUpdate = true;
}

function applyPending() {
  if (pendingDay !== null) { updateGrowth(pendingDay); updateInfo(pendingDay); pendingDay = null; }
}
function loop() {
  raf = 0;
  if (!running) return;
  applyPending();
  controls.update();
  const animating = animateWater(Math.min(0.05, clock.getDelta()));
  if (needsUpdate || controls.autoRotate || animating) { renderer.render(scene, camera); needsUpdate = false; }
  raf = requestAnimationFrame(loop);
}
function start() { running = true; if (!raf) raf = requestAnimationFrame(loop); }
function stop() { running = false; }

function setup() {
  if (!init()) return;
  const DT = window.DT;
  $("t3-slider").max = DT.model.max_day;
  // Pembaruan model hanya diproses saat 3D terlihat (hemat CPU saat timelapse 2D berjalan).
  DT.onDay((d) => { pendingDay = d; needsUpdate = true; if (running) return; if (!pane.hidden) start(); });
  applyPending();
  $("t3-slider").addEventListener("input", (e) => DT.setDay(parseFloat(e.target.value)));
  $("water-preview").addEventListener("change", (e) => { previewOn = e.target.checked; updateOverlay(); needsUpdate = true; });
  irrState = (window.DT_SENSOR && window.DT_SENSOR.irrigation) || irrState;
  updateOverlay();
  $("cam-reset").addEventListener("click", resetCamera);
  $("cam-side").addEventListener("click", () => setPreset("side"));
  $("cam-top").addEventListener("click", () => setPreset("top"));
  $("cam-in").addEventListener("click", () => zoomBy(0.8));
  $("cam-out").addEventListener("click", () => zoomBy(1.25));
  $("cam-rotate").addEventListener("change", (e) => { controls.autoRotate = e.target.checked; needsUpdate = true; });
  const section = (on) => {   // pot transparan: lihat media tanam dan akar di dalamnya
    potMat.transparent = on; potMat.opacity = on ? 0.22 : 1; potMat.depthWrite = !on; potMat.needsUpdate = true;
    mediaSideMat.transparent = on; mediaSideMat.opacity = on ? 0.5 : 1; mediaSideMat.depthWrite = !on; mediaSideMat.needsUpdate = true;
    needsUpdate = true;
  };
  $("cam-section").addEventListener("change", (e) => section(e.target.checked));
  section($("cam-section").checked);
  if (!pane.hidden) start();
}

// Status penyiraman dari telemetry aktual (diperbarui oleh monitor.js tiap polling).
document.addEventListener("dt:sensor", (e) => {
  irrState = e.detail.irrigation || null;
  if (renderer) { updateOverlay(); needsUpdate = true; if (!pane.hidden && !running) start(); }
});

function whenReady(fn) {
  if (window.DT && window.DT.ready) fn(); else document.addEventListener("dt:growth-ready", fn, { once: true });
}

// Inisialisasi WebGL hanya saat 3D View pertama kali dibuka.
document.addEventListener("dt:view", (e) => {
  if (e.detail === "3d") {
    if (!started) { started = true; whenReady(setup); }
    else if (renderer) { resize(); start(); }
  } else stop();
});
document.addEventListener("visibilitychange", () => {
  if (document.hidden) stop(); else if (renderer && !pane.hidden) start();
});
// Modul dimuat deferred: jika tab 3D sudah dibuka sebelum modul siap, mulai sekarang.
if (!pane.hidden && !started) { started = true; whenReady(setup); }
